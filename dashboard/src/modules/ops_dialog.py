"""
Ops & Maintenance Dialogs for Strix Halo Command Center (v8.8.3)
Adaptive Light/Dark + Bilingual (简体中文 / English) PyQt6 Maintenance Center:
  - Tab 0: Z13 Smart Router (:8082) & Muse Glimmer 1.5 (:8081)
  - Tab 1: Jev / NPU (FastFlowLM Decision Server)
  - Optional Tab: Clash (verge-mihomo Proxy Core, shown when installed)
  - Optional Tab: NodeBabyLink Mesh (owjdxb.service, shown when installed)
  - Final Tab: System (Router, Muse, z13ctl, z13-refresh, diagnostics)
"""
import json
from threading import Thread

from PyQt6.QtCore import QObject, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from modules.i18n import I18nManager
from modules.ui_theme import (
    _set_btn_style,
    detect_system_theme,
    get_dialog_qss,
    icon_color,
    retheme_icons,
    set_themed_icon,
    svg_icon,
    sync_service_buttons,
)


class _DictRelay(QObject):
    got = pyqtSignal(dict)


class _TextRelay(QObject):
    got = pyqtSignal(str)


class _ResultRelay(QObject):
    done = pyqtSignal(bool, str)


def _safe_emit(relay, sig_name, *args):
    try:
        getattr(relay, sig_name).emit(*args)
    except RuntimeError:
        pass


def _set_badge(lbl, text, state):
    lbl.setText(text)
    lbl.setProperty("state", state)
    lbl.style().unpolish(lbl)
    lbl.style().polish(lbl)


def _make_btn(text, obj_name="btn", icon_name=None, role="muted", height=30, checkable=False, mode="dark"):
    b = QPushButton(text)
    b.setObjectName(obj_name)
    b.setFixedHeight(height)
    b.setCheckable(checkable)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon_name:
        set_themed_icon(b, icon_name, role, 13, mode)
    return b


def _make_console(i18n, ph_key):
    wrap = QFrame()
    wrap.setObjectName("console_wrap")
    v = QVBoxLayout(wrap)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(0)

    hdr = QFrame()
    hdr.setObjectName("console_hdr")
    h = QHBoxLayout(hdr)
    h.setContentsMargins(10, 5, 8, 5)
    lbl = QLabel(i18n.t("console_title"))
    lbl.setObjectName("card_title")
    h.addWidget(lbl)
    h.addStretch()

    clear_btn = QPushButton(i18n.t("btn_clear"))
    clear_btn.setObjectName("btn")
    clear_btn.setFixedHeight(20)
    clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    h.addWidget(clear_btn)
    v.addWidget(hdr)

    edit = QPlainTextEdit()
    edit.setObjectName("console")
    edit.setReadOnly(True)
    edit.setPlaceholderText(i18n.t(ph_key))
    v.addWidget(edit, 1)

    clear_btn.clicked.connect(edit.clear)
    wrap._hdr_lbl = lbl
    wrap._clear_btn = clear_btn
    wrap._ph_key = ph_key
    return wrap, edit


class OpsLogsDialog(QDialog):
    """Scrollable non-blocking log viewer for any Ops service."""

    def __init__(self, title, fetch_fn, parent=None, theme_watcher=None, i18n=None):
        super().__init__(parent)
        self._fetch_fn = fetch_fn
        self._theme_watcher = theme_watcher
        self._i18n = i18n or I18nManager(self)
        self._theme_mode = theme_watcher.mode if theme_watcher else detect_system_theme()
        self._closed = False
        self.setWindowTitle(title)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(800, 500)
        self._relay = _TextRelay()
        self._relay.got.connect(self._apply)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr = QFrame()
        hdr.setObjectName("dlg_header")
        hh = QHBoxLayout(hdr)
        hh.setContentsMargins(16, 12, 14, 12)
        hh.setSpacing(10)
        bar = QFrame()
        bar.setObjectName("accent_bar")
        bar.setFixedSize(3, 16)
        hh.addWidget(bar)
        t = QLabel(title)
        t.setObjectName("dlg_title")
        hh.addWidget(t)
        hh.addStretch()

        self._ref_btn = _make_btn(self._i18n.t("btn_refresh"), "btn_green", "refresh", "emerald", height=28, mode=self._theme_mode)
        self._ref_btn.clicked.connect(self._refresh)
        hh.addWidget(self._ref_btn)

        close_btn = QPushButton()
        close_btn.setObjectName("close_btn")
        set_themed_icon(close_btn, "close", "muted", 14, self._theme_mode)
        close_btn.setFixedSize(28, 28)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        hh.addWidget(close_btn)
        root.addWidget(hdr)

        body = QVBoxLayout()
        body.setContentsMargins(14, 12, 14, 14)
        self._view = QPlainTextEdit()
        self._view.setObjectName("console")
        self._view.setReadOnly(True)
        self._view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        wrap = QFrame()
        wrap.setObjectName("console_wrap")
        wv = QVBoxLayout(wrap)
        wv.setContentsMargins(1, 1, 1, 1)
        wv.addWidget(self._view)
        body.addWidget(wrap)
        root.addLayout(body, 1)

        self.apply_theme(self._theme_mode)
        if self._theme_watcher is not None:
            self._theme_watcher.changed.connect(self.apply_theme)
        self.finished.connect(self._on_finished)
        self._refresh()

    def _on_finished(self):
        self._closed = True
        if self._theme_watcher is not None:
            try:
                self._theme_watcher.changed.disconnect(self.apply_theme)
            except Exception:
                pass

    def apply_theme(self, mode):
        self._theme_mode = mode
        self.setStyleSheet(get_dialog_qss(mode))
        retheme_icons(self, mode)

    def _refresh(self):
        self._view.setPlainText("Loading logs…" if self._i18n.lang == "en" else "正在读取日志…")

        def work():
            try:
                txt = self._fetch_fn() or "(no logs)"
            except Exception as e:
                txt = f"Error reading logs: {e}"
            if not self._closed:
                _safe_emit(self._relay, "got", txt)

        Thread(target=work, daemon=True).start()

    def _apply(self, txt):
        if self._closed:
            return
        self._view.setPlainText(txt)
        sb = self._view.verticalScrollBar()
        sb.setValue(sb.maximum())


class ModelPullDialog(QDialog):
    """Live streaming progress dialog for pulling FastFlowLM decision models."""

    def __init__(self, jev_ctrl, model_tag, parent=None, theme_watcher=None, i18n=None):
        super().__init__(parent)
        self._jev = jev_ctrl
        self._tag = model_tag
        self._theme_watcher = theme_watcher
        self._i18n = i18n or I18nManager(self)
        self._theme_mode = theme_watcher.mode if theme_watcher else detect_system_theme()
        self._proc_holder = {}
        self._closed = False
        self.succeeded = False
        self.setWindowTitle(f"{self._i18n.t('btn_pull_model')} — {model_tag}")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(700, 420)

        self._line_relay = _TextRelay()
        self._line_relay.got.connect(self._append_line)
        self._done_relay = _ResultRelay()
        self._done_relay.done.connect(self._on_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        self._status = QLabel()
        self._status.setObjectName("badge")
        msg = f"正在通过 FastFlowLM 拉取 {model_tag}…" if self._i18n.lang == "zh" else f"Downloading {model_tag} via FastFlowLM…"
        _set_badge(self._status, msg, "loading")
        top.addWidget(self._status)
        top.addStretch()
        root.addLayout(top)

        wrap, self._console = _make_console(self._i18n, "ph_jev")
        root.addWidget(wrap, 1)

        footer = QHBoxLayout()
        footer.addStretch()
        self._close_btn = _make_btn(self._i18n.t("btn_done"), "btn", height=30, mode=self._theme_mode)
        self._close_btn.setEnabled(False)
        self._close_btn.clicked.connect(self.accept)
        footer.addWidget(self._close_btn)
        root.addLayout(footer)

        self.apply_theme(self._theme_mode)
        if self._theme_watcher is not None:
            self._theme_watcher.changed.connect(self.apply_theme)
        self.finished.connect(self._on_finished)
        self._start()

    def _on_finished(self):
        self._closed = True
        proc = self._proc_holder.get("proc")
        if proc is not None and proc.poll() is None:
            def _stop_proc(p=proc):
                try:
                    p.terminate()
                    p.wait(timeout=1.5)
                except Exception:
                    try:
                        p.kill()
                        p.wait(timeout=1.0)
                    except Exception:
                        pass
            Thread(target=_stop_proc, daemon=True).start()
        if self._theme_watcher is not None:
            try:
                self._theme_watcher.changed.disconnect(self.apply_theme)
            except Exception:
                pass

    def apply_theme(self, mode):
        self._theme_mode = mode
        self.setStyleSheet(get_dialog_qss(mode))
        retheme_icons(self, mode)

    def _start(self):
        def work():
            ok, err = self._jev.pull_model_stream(
                self._tag,
                lambda line: (not self._closed) and _safe_emit(self._line_relay, "got", line),
                proc_holder=self._proc_holder,
            )
            if not self._closed:
                _safe_emit(self._done_relay, "done", ok, err)

        Thread(target=work, daemon=True).start()

    def _append_line(self, line):
        if self._closed:
            return
        self._console.appendPlainText(line.rstrip("\n"))
        sb = self._console.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _on_done(self, ok, err):
        if self._closed:
            return
        self.succeeded = ok
        self._close_btn.setEnabled(True)
        if ok:
            msg = f"校验通过 · {self._tag} 已就绪" if self._i18n.lang == "zh" else f"Verified · {self._tag} ready"
            _set_badge(self._status, msg, "serving")
        else:
            msg = f"失败 · {err}" if self._i18n.lang == "zh" else f"Failed · {err}"
            _set_badge(self._status, msg, "stopped")


class OpsMaintenanceDialog(QDialog):
    """Unified Ops & Maintenance Center (Router & Muse, Jev NPU, optional Clash/NodeBabyLink, System)."""

    _LEGACY_TAB_MAP = {0: "router", 1: "jev", 2: "clash", 3: "nblink", 4: "sys"}

    def __init__(self, ops_mgr, initial_tab=0, parent=None, theme_watcher=None, i18n=None):
        super().__init__(parent)
        self.ops = ops_mgr
        self._theme_watcher = theme_watcher
        self._i18n = i18n or I18nManager(self)
        self._theme_mode = theme_watcher.mode if theme_watcher else detect_system_theme()
        self._closed = False
        self._i18n_bindings = []
        self._consoles = []
        self._last_router = None
        self._last_muse = None
        self._last_jev = None
        self._last_clash = None
        self._last_nb = None
        self._last_sys = None
        self._svc_busy = set()
        self._refresh_inflight = set()

        self.setWindowTitle(self._i18n.t("ops_win_title"))
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(780, 650)

        self._rtr_relay = _DictRelay()
        self._rtr_relay.got.connect(self._apply_router_muse)
        self._rtr_out_relay = _ResultRelay()
        self._rtr_out_relay.done.connect(self._on_rtr_output)

        self._jev_relay = _DictRelay()
        self._jev_relay.got.connect(self._apply_jev)
        self._clash_relay = _DictRelay()
        self._clash_relay.got.connect(self._apply_clash)
        self._nb_relay = _DictRelay()
        self._nb_relay.got.connect(self._apply_nb)
        self._sys_relay = _DictRelay()
        self._sys_relay.got.connect(self._apply_sys)

        self._jev_out_relay = _ResultRelay()
        self._jev_out_relay.done.connect(self._on_jev_output)
        self._clash_out_relay = _ResultRelay()
        self._clash_out_relay.done.connect(self._on_clash_output)
        self._nb_out_relay = _ResultRelay()
        self._nb_out_relay.done.connect(self._on_nb_output)
        self._sys_out_relay = _TextRelay()
        self._sys_out_relay.got.connect(self._on_sys_output)

        self._clash_selectors = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())

        self._tab_specs = [
            ("router", "zap", "tab_router", self._build_router_tab),
            ("jev", "cpu", "tab_jev", self._build_jev_tab),
        ]
        if self.ops.clash.is_installed():
            self._tab_specs.append(("clash", "globe", "tab_clash", self._build_clash_tab))
        if self.ops.nblink.is_installed():
            self._tab_specs.append(("nblink", "link", "tab_nb", self._build_nb_tab))
        self._tab_specs.append(("sys", "wrench", "tab_sys", self._build_sys_tab))

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        for _tid, _icon, tkey, builder in self._tab_specs:
            self.tabs.addTab(builder(), self._t(tkey))
        self.tabs.setIconSize(QSize(13, 13))

        want_id = initial_tab if isinstance(initial_tab, str) else self._LEGACY_TAB_MAP.get(initial_tab, "router")
        start_idx = next((i for i, spec in enumerate(self._tab_specs) if spec[0] == want_id), 0)
        self.tabs.setCurrentIndex(start_idx)
        self.tabs.currentChanged.connect(lambda _: self._refresh_current_tab())
        root.addWidget(self.tabs, 1)

        self.apply_theme(self._theme_mode)
        if self._theme_watcher is not None:
            self._theme_watcher.changed.connect(self.apply_theme)
        self._i18n.changed.connect(self.apply_language)
        self.finished.connect(self._on_finished)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_current_tab)
        self._timer.start(4000)
        self._refresh_all()

    def _t(self, key):
        return self._i18n.t(key)

    def _bind(self, widget, key):
        self._i18n_bindings.append((widget, key))
        return widget

    def _on_finished(self):
        self._closed = True
        self._timer.stop()
        if self._theme_watcher is not None:
            try:
                self._theme_watcher.changed.disconnect(self.apply_theme)
            except Exception:
                pass
        try:
            self._i18n.changed.disconnect(self.apply_language)
        except Exception:
            pass

    def apply_theme(self, mode):
        if self._closed:
            return
        self._theme_mode = mode
        self.setStyleSheet(get_dialog_qss(mode))
        if self._last_router or self._last_muse:
            self._apply_router_muse({"router": self._last_router or {}, "muse": self._last_muse or {}})
        if self._last_jev:
            self._apply_jev(self._last_jev)
        if self._last_clash:
            self._apply_clash(self._last_clash)
        if self._last_nb:
            self._apply_nb(self._last_nb)
        retheme_icons(self, mode)
        c = icon_color("muted", mode)
        for i, (_tid, icon_name, _tkey, _builder) in enumerate(self._tab_specs):
            self.tabs.setTabIcon(i, svg_icon(icon_name, c, 13))

    def apply_language(self, _lang=None):
        if self._closed:
            return
        self.setWindowTitle(self._t("ops_win_title"))
        for i, (_tid, _icon_name, key, _builder) in enumerate(self._tab_specs):
            self.tabs.setTabText(i, self._t(key))
        for widget, key in self._i18n_bindings:
            widget.setText(self._t(key))
            widget.updateGeometry()
        for wrap, edit in self._consoles:
            wrap._hdr_lbl.setText(self._t("console_title"))
            wrap._clear_btn.setText(self._t("btn_clear"))
            edit.setPlaceholderText(self._t(wrap._ph_key))
        if hasattr(self, "_sys_svc_lbls"):
            for unit, lbl_en, lbl_zh in self.ops.sysops._service_entries():
                if unit in self._sys_svc_lbls:
                    self._sys_svc_lbls[unit].setText(lbl_zh if self._i18n.lang == "zh" else lbl_en)
        if self._last_router or self._last_muse:
            self._apply_router_muse({"router": self._last_router or {}, "muse": self._last_muse or {}})
        if self._last_jev:
            self._apply_jev(self._last_jev)
        if self._last_clash:
            self._apply_clash(self._last_clash)
        if self._last_nb:
            self._apply_nb(self._last_nb)
        if self._last_sys:
            self._apply_sys(self._last_sys)

    def _build_header(self):
        hdr = QFrame()
        hdr.setObjectName("dlg_header")
        h = QHBoxLayout(hdr)
        h.setContentsMargins(18, 12, 14, 12)
        h.setSpacing(10)

        bar = QFrame()
        bar.setObjectName("accent_bar")
        bar.setFixedSize(3, 18)
        h.addWidget(bar)

        t_col = QVBoxLayout()
        t_col.setSpacing(1)
        title = self._bind(QLabel(self._t("ops_hdr_title")), "ops_hdr_title")
        title.setObjectName("dlg_title")
        sub = self._bind(QLabel(self._t("ops_hdr_sub")), "ops_hdr_sub")
        sub.setObjectName("dlg_sub")
        t_col.addWidget(title)
        t_col.addWidget(sub)
        h.addLayout(t_col)
        h.addStretch()

        lang_btn = self._bind(_make_btn(self._t("btn_lang_toggle"), "btn", height=28, mode=self._theme_mode), "btn_lang_toggle")
        lang_btn.setToolTip(self._t("tip_lang_toggle"))
        lang_btn.clicked.connect(self._i18n.toggle)
        h.addWidget(lang_btn)

        ref_btn = self._bind(_make_btn(self._t("btn_refresh"), "btn", "refresh", "muted", height=28, mode=self._theme_mode), "btn_refresh")
        ref_btn.clicked.connect(self._refresh_all)
        h.addWidget(ref_btn)

        close_btn = QPushButton()
        close_btn.setObjectName("close_btn")
        set_themed_icon(close_btn, "close", "muted", 14, self._theme_mode)
        close_btn.setFixedSize(28, 28)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        h.addWidget(close_btn)
        return hdr

    def _make_card(self, title_key):
        card = QFrame()
        card.setObjectName("card")
        v = QVBoxLayout(card)
        v.setContentsMargins(16, 13, 16, 13)
        v.setSpacing(10)
        t = self._bind(QLabel(self._t(title_key)), title_key)
        t.setObjectName("card_title")
        v.addWidget(t)
        return card, v

    def _kv_row(self, grid, row, col_offset, label_key, initial="--"):
        k = self._bind(QLabel(self._t(label_key)), label_key)
        k.setObjectName("kv_key")
        v = QLabel(initial)
        v.setObjectName("kv_val")
        v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(k, row, col_offset)
        grid.addWidget(v, row, col_offset + 1)
        return v

    # ------------------------------------------------------------------
    # TAB 0: Z13 Smart Router (:8082) & Muse Glimmer 1.5 (:8081)
    # ------------------------------------------------------------------
    def _build_router_tab(self):
        w = QWidget()
        root = QVBoxLayout(w)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # Card 1: Z13 Smart Router (:8082)
        c1, v1 = self._make_card("rtr_card_srv")
        v1.setSpacing(8)
        top1 = QHBoxLayout()
        top1.setSpacing(8)
        self._rtr_badge = QLabel(self._t("st_checking"))
        self._rtr_badge.setObjectName("badge")
        top1.addWidget(self._rtr_badge)
        top1.addStretch()

        self._rtr_ctl_btns = {}
        for key, act, ic in [("btn_start", "start", "play"), ("btn_stop", "stop", "stop"), ("btn_restart", "restart", "refresh")]:
            b = self._bind(_make_btn(self._t(key), "btn", ic, "dim", height=26, mode=self._theme_mode), key)
            b.setEnabled(False)
            b.clicked.connect(lambda _, a=act: self._rtr_service_action(a))
            self._rtr_ctl_btns[act] = b
            top1.addWidget(b)
        v1.addLayout(top1)

        g1 = QGridLayout()
        g1.setHorizontalSpacing(16)
        g1.setVerticalSpacing(5)
        self._rtr_ep_val = self._kv_row(g1, 0, 0, "kv_rtr_endpoint")
        self._rtr_be_val = self._kv_row(g1, 0, 2, "kv_rtr_backends")
        self._rtr_tr_val = self._kv_row(g1, 1, 0, "kv_rtr_traffic")
        self._rtr_jg_val = self._kv_row(g1, 1, 2, "kv_rtr_jev_gate")
        self._rtr_wm_val = self._kv_row(g1, 2, 0, "kv_rtr_warmup")
        self._rtr_tt_val = self._kv_row(g1, 2, 2, "kv_rtr_ttft")
        g1.setColumnStretch(1, 1)
        g1.setColumnStretch(3, 1)
        v1.addLayout(g1)

        pol = QHBoxLayout()
        pol.setSpacing(6)
        plbl = self._bind(QLabel(self._t("lbl_rtr_policy")), "lbl_rtr_policy")
        plbl.setObjectName("kv_key")
        pol.addWidget(plbl)

        self._rtr_warmup_btn = self._bind(_make_btn(self._t("btn_shadow_warmup"), "btn", "zap", "muted", height=26, checkable=True, mode=self._theme_mode), "btn_shadow_warmup")
        self._rtr_warmup_btn.clicked.connect(lambda c: self._rtr_update_policy({"shadow_warmup": bool(c)}))
        pol.addWidget(self._rtr_warmup_btn)

        self._rtr_guard_btn = self._bind(_make_btn(self._t("btn_guard_block"), "btn", "shield", "muted", height=26, checkable=True, mode=self._theme_mode), "btn_guard_block")
        self._rtr_guard_btn.clicked.connect(lambda c: self._rtr_update_policy({"block_destructive": bool(c)}))
        pol.addWidget(self._rtr_guard_btn)

        self._rtr_nsfw_btn = self._bind(_make_btn(self._t("btn_nsfw_muse"), "btn", "zap", "muted", height=26, checkable=True, mode=self._theme_mode), "btn_nsfw_muse")
        self._rtr_nsfw_btn.clicked.connect(lambda c: self._rtr_update_policy({"route_nsfw_to_muse": bool(c)}))
        pol.addWidget(self._rtr_nsfw_btn)

        self._rtr_eff_btns = {}
        for eff in ("low", "medium", "high", "xhigh"):
            eb = _make_btn(eff.title(), "btn", height=26, checkable=True, mode=self._theme_mode)
            eb.setMinimumWidth(52)
            eb.clicked.connect(lambda _, e=eff: self._rtr_update_policy({"warmup_effort": e}))
            self._rtr_eff_btns[eff] = eb
            pol.addWidget(eb)

        pol.addStretch()
        rst_stat_btn = self._bind(_make_btn(self._t("btn_reset_stats"), "btn", "broom", "muted", height=26, mode=self._theme_mode), "btn_reset_stats")
        rst_stat_btn.clicked.connect(self._rtr_reset_stats)
        pol.addWidget(rst_stat_btn)
        v1.addLayout(pol)
        root.addWidget(c1)

        # Card 2: Muse Glimmer 1.5 (:8081)
        c2, v2 = self._make_card("muse_card_srv")
        v2.setSpacing(8)
        top2 = QHBoxLayout()
        top2.setSpacing(8)
        self._muse_badge = QLabel(self._t("st_checking"))
        self._muse_badge.setObjectName("badge")
        top2.addWidget(self._muse_badge)
        top2.addStretch()

        self._muse_ctl_btns = {}
        for key, act, ic in [("btn_start", "start", "play"), ("btn_stop", "stop", "stop"), ("btn_restart", "restart", "refresh")]:
            b = self._bind(_make_btn(self._t(key), "btn", ic, "dim", height=26, mode=self._theme_mode), key)
            b.setEnabled(False)
            b.clicked.connect(lambda _, a=act: self._muse_service_action(a))
            self._muse_ctl_btns[act] = b
            top2.addWidget(b)
        v2.addLayout(top2)

        g2 = QGridLayout()
        g2.setHorizontalSpacing(16)
        g2.setVerticalSpacing(5)
        self._muse_eng_val = self._kv_row(g2, 0, 0, "kv_muse_engine")
        self._muse_slt_val = self._kv_row(g2, 0, 2, "kv_muse_slots")
        self._muse_tps_val = self._kv_row(g2, 1, 0, "kv_muse_tps")
        self._muse_cch_val = self._kv_row(g2, 1, 2, "kv_muse_cache")
        g2.setColumnStretch(1, 1)
        g2.setColumnStretch(3, 1)
        v2.addLayout(g2)
        root.addWidget(c2)

        # Action row
        act_row = QHBoxLayout()
        act_row.setSpacing(7)
        rtr_test_btn = self._bind(_make_btn(self._t("btn_rtr_selftest"), "btn_green", "zap", "emerald", height=29, mode=self._theme_mode), "btn_rtr_selftest")
        rtr_test_btn.clicked.connect(self._rtr_run_test)
        self._rtr_test_btn = rtr_test_btn
        act_row.addWidget(rtr_test_btn)

        muse_bench_btn = self._bind(_make_btn(self._t("btn_muse_bench"), "btn_sky", "activity", "sky", height=29, mode=self._theme_mode), "btn_muse_bench")
        muse_bench_btn.clicked.connect(self._muse_run_bench)
        self._muse_bench_btn = muse_bench_btn
        act_row.addWidget(muse_bench_btn)

        rec_btn = self._bind(_make_btn(self._t("btn_recent_routes"), "btn", "sliders", "muted", height=29, mode=self._theme_mode), "btn_recent_routes")
        rec_btn.clicked.connect(self._rtr_show_recent)
        act_row.addWidget(rec_btn)

        rlog_btn = self._bind(_make_btn(self._t("btn_rtr_logs"), "btn", "terminal", "muted", height=29, mode=self._theme_mode), "btn_rtr_logs")
        rlog_btn.clicked.connect(
            lambda: OpsLogsDialog(
                self._t("logs_rtr_title"), self.ops.router.get_logs, self, theme_watcher=self._theme_watcher, i18n=self._i18n
            ).exec()
        )
        act_row.addWidget(rlog_btn)

        mlog_btn = self._bind(_make_btn(self._t("btn_muse_logs"), "btn", "terminal", "muted", height=29, mode=self._theme_mode), "btn_muse_logs")
        mlog_btn.clicked.connect(
            lambda: OpsLogsDialog(
                self._t("logs_muse_title"), self.ops.muse.get_logs, self, theme_watcher=self._theme_watcher, i18n=self._i18n
            ).exec()
        )
        act_row.addWidget(mlog_btn)
        act_row.addStretch()
        root.addLayout(act_row)

        wrap, self._rtr_console = _make_console(self._i18n, "ph_router")
        self._consoles.append((wrap, self._rtr_console))
        root.addWidget(wrap, 1)
        return w

    def _fmt_up(self, secs):
        if secs is None:
            return "--"
        secs = int(secs)
        if secs < 60:
            return f"{secs}s"
        if secs < 3600:
            return f"{secs // 60}m"
        return f"{secs // 3600}h{(secs % 3600) // 60}m"

    def _refresh_router_muse(self):
        if "rtr" in self._refresh_inflight:
            return
        self._refresh_inflight.add("rtr")
        def work():
            try:
                data = {
                    "router": self.ops.router.get_status(),
                    "muse": self.ops.muse.get_status(),
                }
                if not self._closed:
                    _safe_emit(self._rtr_relay, "got", data)
            finally:
                self._refresh_inflight.discard("rtr")
        Thread(target=work, daemon=True).start()

    def _apply_router_muse(self, data):
        if self._closed:
            return
        rtr = data.get("router") or {}
        muse = data.get("muse") or {}
        self._last_router = rtr
        self._last_muse = muse

        # Apply Router card
        rst = rtr.get("state", "stopped")
        rtr_installed = rst != "not_installed"
        rlbl = (
            self._t("st_not_installed") if not rtr_installed
            else self._t("st_degraded") if rst == "warning"
            else (self._t(f"st_{rst}") if f"st_{rst}" in ("st_serving", "st_loading", "st_stopped") else rst.upper())
        )
        b_up = rtr.get("backends_up", 0)
        _set_badge(self._rtr_badge, f"●  {rlbl} · v{rtr.get('version', '--')} · {b_up}/3", "stopped" if not rtr_installed else rst)
        self._rtr_ep_val.setText(f"127.0.0.1:{rtr.get('port', 8082)}/v1 · up {self._fmt_up(rtr.get('uptime_secs'))}")
        b = rtr.get("backends") or {}
        self._rtr_be_val.setText(
            f"Jev {'✓' if b.get('jev') else '✗'} · Qwen4 {'✓' if b.get('qwen4') else '✗'} · Muse {'✓' if b.get('muse') else '✗'}"
        )
        self._rtr_tr_val.setText(
            f"Total {rtr.get('requests_total', 0)} · Q4 {rtr.get('routed_qwen4', 0)} / Muse {rtr.get('routed_muse', 0)} "
            f"(aff {rtr.get('affinity_kept_muse', 0)}, nsfw {rtr.get('nsfw_routed_muse', 0)}, fo {rtr.get('failovers', 0)})"
        )
        gate = rtr.get("gpu_gate") or {}
        self._rtr_jg_val.setText(
            f"avg {rtr.get('jev_avg_ms', 0):.0f}ms / p95 {rtr.get('jev_p95_ms', 0):.0f}ms · sw {gate.get('backend_switches', 0)}"
        )
        self._rtr_wm_val.setText(
            f"ok {rtr.get('warmups_ok', 0)} · hit {rtr.get('warmup_hits_on_escalation', 0)} · cache {rtr.get('cache_hit_pct', 0):.1f}%"
        )
        self._rtr_tt_val.setText(
            f"Q4 {rtr.get('qwen4_ttft_p50_ms', 0):.0f}ms / Muse {rtr.get('muse_ttft_p50_ms', 0):.0f}ms · guard {rtr.get('destructive_blocked', 0)}/{rtr.get('destructive_flagged', 0)}"
        )

        cfg = rtr.get("config") or {}
        rtr_up = rst in ("serving", "warning")
        self._rtr_warmup_btn.blockSignals(True)
        self._rtr_warmup_btn.setEnabled(rtr_up)
        self._rtr_warmup_btn.setChecked(bool(cfg.get("shadow_warmup", True)))
        self._rtr_warmup_btn.blockSignals(False)

        self._rtr_guard_btn.blockSignals(True)
        self._rtr_guard_btn.setEnabled(rtr_up)
        self._rtr_guard_btn.setChecked(bool(cfg.get("block_destructive", False)))
        self._rtr_guard_btn.blockSignals(False)

        self._rtr_nsfw_btn.blockSignals(True)
        self._rtr_nsfw_btn.setEnabled(rtr_up)
        self._rtr_nsfw_btn.setChecked(bool(cfg.get("route_nsfw_to_muse", False)))
        self._rtr_nsfw_btn.blockSignals(False)

        cur_eff = cfg.get("warmup_effort", "medium")
        for eff, eb in self._rtr_eff_btns.items():
            eb.blockSignals(True)
            eb.setEnabled(rtr_up)
            eb.setChecked(rtr_up and eff == cur_eff)
            eb.blockSignals(False)

        sync_service_buttons(
            self._rtr_ctl_btns["start"], self._rtr_ctl_btns["stop"], self._rtr_ctl_btns["restart"],
            rst, mode=self._theme_mode, busy=("router" in self._svc_busy), avail=rtr_installed, compact=False,
        )
        rtr_test_ok = rtr_up and ("rtr_test" not in self._svc_busy)
        _set_btn_style(self._rtr_test_btn, "btn_green" if rtr_test_ok else "btn", rtr_test_ok, "zap", "emerald", 12, self._theme_mode)

        # Apply Muse card
        mst = muse.get("state", "stopped")
        muse_installed = mst != "not_installed"
        mlbl = (
            self._t("st_not_installed") if not muse_installed
            else (self._t(f"st_{mst}") if f"st_{mst}" in ("st_serving", "st_loading", "st_stopped") else mst.upper())
        )
        ctx_len = muse.get("context_length") or 1048576
        ctx_m = f"{ctx_len // 1048576}M" if ctx_len >= 1048576 else f"{ctx_len // 1024}K"
        _set_badge(self._muse_badge, f"●  {mlbl} · glimmer_1_5 · {ctx_m}", "stopped" if not muse_installed else mst)
        self._muse_eng_val.setText(f"osmos v{muse.get('version', '--')} · {ctx_m} ctx · up {self._fmt_up(muse.get('uptime_secs'))}")
        self._muse_slt_val.setText(f"run {muse.get('running', 0)}/4 · SSD {muse.get('disk_slots_gib', 0):.2f} GiB · stuck {muse.get('loop_stuck', 0)}")
        ptps = f"{muse['prefill_tps']:.0f}" if muse.get("prefill_tps") else "--"
        dtps = f"{muse['decode_tps']:.1f}" if muse.get("decode_tps") else "--"
        self._muse_tps_val.setText(f"Pre {ptps} tok/s · Dec {dtps} tok/s")
        self._muse_cch_val.setText(
            f"{muse.get('cache_hit_pct', 0):.1f}% ({muse.get('cached_tokens', 0):,} tok · reuse {muse.get('reuse_hits', 0)})"
        )
        sync_service_buttons(
            self._muse_ctl_btns["start"], self._muse_ctl_btns["stop"], self._muse_ctl_btns["restart"],
            mst, mode=self._theme_mode, busy=("muse" in self._svc_busy), avail=muse_installed, compact=False,
        )
        muse_up = mst == "serving" and ("muse_bench" not in self._svc_busy)
        _set_btn_style(self._muse_bench_btn, "btn_sky" if muse_up else "btn", muse_up, "activity", "sky", 12, self._theme_mode)

    def _rtr_service_action(self, act):
        if "router" in self._svc_busy:
            return
        self._svc_busy.add("router")
        sync_service_buttons(
            self._rtr_ctl_btns["start"], self._rtr_ctl_btns["stop"], self._rtr_ctl_btns["restart"],
            (self._last_router or {}).get("state", "stopped"), mode=self._theme_mode, busy=True, compact=False,
        )
        self._rtr_console.setPlainText(f"systemctl --user {act} z13-router.service…")
        def work():
            ok, err = False, "unknown error"
            try:
                ok, err = self.ops.router.service_action(act)
            except Exception as e:
                err = str(e)
            finally:
                self._svc_busy.discard("router")
            if not self._closed:
                _safe_emit(self._rtr_out_relay, "done", ok, f"z13-router {act}: {'OK' if ok else err}")
                self._refresh_router_muse()
        Thread(target=work, daemon=True).start()

    def _muse_service_action(self, act):
        if "muse" in self._svc_busy:
            return
        self._svc_busy.add("muse")
        sync_service_buttons(
            self._muse_ctl_btns["start"], self._muse_ctl_btns["stop"], self._muse_ctl_btns["restart"],
            (self._last_muse or {}).get("state", "stopped"), mode=self._theme_mode, busy=True, compact=False,
        )
        self._rtr_console.setPlainText(f"systemctl --user {act} osmos-muse-glimmer.service…")
        def work():
            ok, err = False, "unknown error"
            try:
                ok, err = self.ops.muse.service_action(act)
            except Exception as e:
                err = str(e)
            finally:
                self._svc_busy.discard("muse")
            if not self._closed:
                _safe_emit(self._rtr_out_relay, "done", ok, f"osmos-muse-glimmer {act}: {'OK' if ok else err}")
                self._refresh_router_muse()
        Thread(target=work, daemon=True).start()

    def _rtr_update_policy(self, patch):
        def work():
            ok, res = self.ops.router.update_config(patch)
            if not self._closed:
                prefix = "Policy updated" if ok else "Policy update failed"
                _safe_emit(self._rtr_out_relay, "done", ok, f"{prefix}: {json.dumps(res.get('config', res), ensure_ascii=False)}")
                self._refresh_router_muse()
        Thread(target=work, daemon=True).start()

    def _rtr_reset_stats(self):
        def work():
            ok, _ = self.ops.router.reset_stats()
            if not self._closed:
                _safe_emit(self._rtr_out_relay, "done", ok, "Router telemetry counters reset." if ok else "Reset failed.")
                self._refresh_router_muse()
        Thread(target=work, daemon=True).start()

    def _rtr_run_test(self):
        if "rtr_test" in self._svc_busy:
            return
        self._svc_busy.add("rtr_test")
        _set_btn_style(self._rtr_test_btn, "btn", False, "zap", "emerald", 12, self._theme_mode)
        self._rtr_console.setPlainText("Running Z13 Router end-to-end self-test (Jev -> Qwen4 / Muse / Guardrail)…")
        def work():
            try:
                ok, txt = self.ops.router.run_self_test()
            finally:
                self._svc_busy.discard("rtr_test")
            if not self._closed:
                _safe_emit(self._rtr_out_relay, "done", ok, txt)
                self._refresh_router_muse()
        Thread(target=work, daemon=True).start()

    def _muse_run_bench(self):
        if "muse_bench" in self._svc_busy:
            return
        self._svc_busy.add("muse_bench")
        _set_btn_style(self._muse_bench_btn, "btn", False, "activity", "sky", 12, self._theme_mode)
        self._rtr_console.setPlainText("Running Muse Glimmer 1.5 (:8081) quick bench…")
        def work():
            try:
                ok, txt = self.ops.muse.run_quick_bench()
            finally:
                self._svc_busy.discard("muse_bench")
            if not self._closed:
                _safe_emit(self._rtr_out_relay, "done", ok, txt)
                self._refresh_router_muse()
        Thread(target=work, daemon=True).start()

    def _rtr_show_recent(self):
        def work():
            txt = self.ops.router.format_recent_routes()
            if not self._closed:
                _safe_emit(self._rtr_out_relay, "done", True, txt)
        Thread(target=work, daemon=True).start()

    def _on_rtr_output(self, _ok, txt):
        if not self._closed:
            self._rtr_console.setPlainText(txt)

    # ------------------------------------------------------------------
    # TAB 1: Jev / System One NPU (FastFlowLM)
    # ------------------------------------------------------------------
    def _build_jev_tab(self):
        w = QWidget()
        root = QVBoxLayout(w)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        c1, v1 = self._make_card("jev_card_srv")
        top = QHBoxLayout()
        top.setSpacing(8)
        self._jev_badge = QLabel(self._t("st_checking"))
        self._jev_badge.setObjectName("badge")
        top.addWidget(self._jev_badge)
        top.addStretch()

        self._jev_ctl_btns = {}
        for key, act, ic in [("btn_start", "start", "play"), ("btn_stop", "stop", "stop"), ("btn_restart", "restart", "refresh")]:
            b = self._bind(_make_btn(self._t(key), "btn", ic, "dim", height=28, mode=self._theme_mode), key)
            b.setEnabled(False)
            b.clicked.connect(lambda _, a=act: self._jev_service_action(a))
            self._jev_ctl_btns[act] = b
            top.addWidget(b)
        v1.addLayout(top)

        g = QGridLayout()
        g.setHorizontalSpacing(18)
        g.setVerticalSpacing(6)
        self._jev_model_val = self._kv_row(g, 0, 0, "kv_active_model")
        self._jev_endpoint_val = self._kv_row(g, 0, 2, "kv_endpoint")
        self._jev_npu_val = self._kv_row(g, 1, 0, "kv_npu")
        self._jev_rss_val = self._kv_row(g, 1, 2, "kv_mem_mode")
        g.setColumnStretch(1, 1)
        g.setColumnStretch(3, 1)
        v1.addLayout(g)
        root.addWidget(c1)

        c2, v2 = self._make_card("jev_card_model")
        m_row = QHBoxLayout()
        m_row.setSpacing(8)
        self._jev_combo = QComboBox()
        self._jev_combo.setFixedHeight(32)
        for tag, d_en, d_zh in self.ops.jev.DECISION_CATALOG:
            desc = d_zh if self._i18n.lang == "zh" else d_en
            self._jev_combo.addItem(f"{tag}  —  {desc}", tag)
        m_row.addWidget(self._jev_combo, 1)

        switch_btn = self._bind(_make_btn(self._t("btn_apply_model"), "btn_green", "zap", "emerald", height=32, mode=self._theme_mode), "btn_apply_model")
        switch_btn.clicked.connect(self._jev_switch_selected)
        m_row.addWidget(switch_btn)

        pull_btn = self._bind(_make_btn(self._t("btn_pull_model"), "btn", "download", "muted", height=32, mode=self._theme_mode), "btn_pull_model")
        pull_btn.clicked.connect(self._jev_pull_selected)
        m_row.addWidget(pull_btn)
        v2.addLayout(m_row)

        p_row = QHBoxLayout()
        p_row.setSpacing(6)
        plbl = self._bind(QLabel(self._t("lbl_npu_power")), "lbl_npu_power")
        plbl.setObjectName("kv_key")
        p_row.addWidget(plbl)
        self._jev_pmode_btns = {}
        for pm in self.ops.jev.POWER_MODES:
            pk = f"pm_{pm}"
            b = self._bind(_make_btn(self._t(pk), "btn", height=28, checkable=True, mode=self._theme_mode), pk)
            b.setMinimumWidth(82)
            b.clicked.connect(lambda _, m=pm: self._jev_set_pmode(m))
            self._jev_pmode_btns[pm] = b
            p_row.addWidget(b)
        p_row.addStretch()
        v2.addLayout(p_row)
        root.addWidget(c2)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        test_btn = self._bind(_make_btn(self._t("btn_run_selftest"), "btn_green", "zap", "emerald", height=30, mode=self._theme_mode), "btn_run_selftest")
        test_btn.clicked.connect(self._jev_run_test)
        self._jev_test_btn = test_btn
        act_row.addWidget(test_btn)

        diag_btn = self._bind(_make_btn(self._t("btn_npu_diag"), "btn", "activity", "muted", height=30, mode=self._theme_mode), "btn_npu_diag")
        diag_btn.clicked.connect(self._jev_run_diag)
        act_row.addWidget(diag_btn)

        logs_btn = self._bind(_make_btn(self._t("btn_srv_logs"), "btn", "terminal", "muted", height=30, mode=self._theme_mode), "btn_srv_logs")
        logs_btn.clicked.connect(
            lambda: OpsLogsDialog(
                self._t("logs_jev_title"), self.ops.jev.get_logs, self, theme_watcher=self._theme_watcher, i18n=self._i18n
            ).exec()
        )
        act_row.addWidget(logs_btn)
        act_row.addStretch()
        root.addLayout(act_row)

        wrap, self._jev_console = _make_console(self._i18n, "ph_jev")
        self._consoles.append((wrap, self._jev_console))
        root.addWidget(wrap, 1)
        return w

    def _refresh_jev(self):
        if "jev" in self._refresh_inflight:
            return
        self._refresh_inflight.add("jev")
        def work():
            try:
                st = self.ops.jev.get_status()
                if not self._closed:
                    _safe_emit(self._jev_relay, "got", st)
            finally:
                self._refresh_inflight.discard("jev")
        Thread(target=work, daemon=True).start()

    def _apply_jev(self, st):
        if self._closed:
            return
        self._last_jev = st
        jst = st.get("state", "stopped")
        jev_installed = jst != "not_installed"
        st_lbl = (
            self._t("st_not_installed") if not jev_installed
            else (self._t(f"st_{jst}") if f"st_{jst}" in ("st_serving", "st_loading", "st_stopped") else jst.upper())
        )
        _set_badge(self._jev_badge, f"●  {st_lbl} · {st['model']}", "stopped" if not jev_installed else jst)
        self._jev_model_val.setText(st["model"])
        self._jev_endpoint_val.setText(f"http://{st['host']}:{st['port']}/v1/systemone")
        npu_txt = f"{st['npu_platform']} ({st['npu_cols']}) · FW {st['npu_fw']}" if st["npu_ok"] else self._t("st_unavailable")
        self._jev_npu_val.setText(npu_txt)
        rss_s = f"{int(st['rss_mib'])} MiB" if st["rss_mib"] is not None else "--"
        pm_s = self._t(f"pm_{st['pmode']}") if st["pmode"] in self.ops.jev.POWER_MODES else st["pmode"]
        self._jev_rss_val.setText(f"{rss_s} · {pm_s}")

        if not self._jev_combo.view().isVisible():
            installed = set(st.get("installed") or [])
            cat_map = {tag: (d_zh if self._i18n.lang == "zh" else d_en) for tag, d_en, d_zh in self.ops.jev.DECISION_CATALOG}
            for i in range(self._jev_combo.count()):
                tag = self._jev_combo.itemData(i)
                prefix = self._t("tag_ready") if tag in installed else self._t("tag_pull")
                self._jev_combo.setItemText(i, f"{prefix}{tag}  —  {cat_map.get(tag, '')}")

        for pm, btn in self._jev_pmode_btns.items():
            btn.blockSignals(True)
            btn.setChecked(pm == st["pmode"])
            btn.blockSignals(False)

        sync_service_buttons(
            self._jev_ctl_btns["start"], self._jev_ctl_btns["stop"], self._jev_ctl_btns["restart"],
            jst, mode=self._theme_mode, busy=("jev" in self._svc_busy), avail=jev_installed, compact=False,
        )
        jev_running = st["state"] in ("serving", "loading")
        _set_btn_style(self._jev_test_btn, "btn_green" if jev_running else "btn", jev_running, "zap", "emerald", 12, self._theme_mode)

    def _jev_service_action(self, act):
        if "jev" in self._svc_busy:
            return
        self._svc_busy.add("jev")
        sync_service_buttons(
            self._jev_ctl_btns["start"], self._jev_ctl_btns["stop"], self._jev_ctl_btns["restart"],
            (self._last_jev or {}).get("state", "stopped"), mode=self._theme_mode, busy=True, compact=False,
        )
        self._jev_console.setPlainText(f"systemctl --user {act} flm-decision.service…")
        def work():
            ok, err = False, "unknown error"
            try:
                ok, err = self.ops.jev.service_action(act)
            except Exception as e:
                err = str(e)
            finally:
                self._svc_busy.discard("jev")
            if not self._closed:
                _safe_emit(self._jev_out_relay, "done", ok, f"Service {act}: {'OK' if ok else err}")
                _safe_emit(self._jev_relay, "got", self.ops.jev.get_status())
        Thread(target=work, daemon=True).start()

    def _jev_switch_selected(self):
        tag = self._jev_combo.currentData()
        self._jev_console.setPlainText(f"Switching model -> {tag}…")
        def work():
            ok, err = self.ops.jev.switch_model(tag)
            if not self._closed:
                _safe_emit(self._jev_out_relay, "done", ok, f"Switched to {tag}" if ok else err)
                _safe_emit(self._jev_relay, "got", self.ops.jev.get_status())
        Thread(target=work, daemon=True).start()

    def _jev_pull_selected(self):
        tag = self._jev_combo.currentData()
        dlg = ModelPullDialog(self.ops.jev, tag, self, theme_watcher=self._theme_watcher, i18n=self._i18n)
        dlg.exec()
        self._refresh_jev()

    def _jev_set_pmode(self, pm):
        self._jev_console.setPlainText(f"Applying NPU power mode -> {pm}…")
        def work():
            ok, err = self.ops.jev.set_pmode(pm)
            if not self._closed:
                _safe_emit(self._jev_out_relay, "done", ok, f"NPU power mode -> {pm}" if ok else err)
                _safe_emit(self._jev_relay, "got", self.ops.jev.get_status())
        Thread(target=work, daemon=True).start()

    def _jev_run_test(self):
        self._jev_console.setPlainText("Running 2-pass /v1/systemone test on XDNA2 NPU…")
        def work():
            ok, txt = self.ops.jev.run_self_test()
            if not self._closed:
                _safe_emit(self._jev_out_relay, "done", ok, txt)
        Thread(target=work, daemon=True).start()

    def _jev_run_diag(self):
        self._jev_console.setPlainText("Running flm validate && xrt-smi examine…")
        def work():
            txt = self.ops.jev.get_diagnostics()
            if not self._closed:
                _safe_emit(self._jev_out_relay, "done", True, txt)
        Thread(target=work, daemon=True).start()

    def _on_jev_output(self, _ok, txt):
        if not self._closed:
            self._jev_console.setPlainText(txt)

    # ------------------------------------------------------------------
    # Optional TAB: Clash (verge-mihomo)
    # ------------------------------------------------------------------
    def _build_clash_tab(self):
        w = QWidget()
        root = QVBoxLayout(w)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        c1, v1 = self._make_card("clash_card_srv")
        top = QHBoxLayout()
        top.setSpacing(8)
        self._clash_badge = QLabel(self._t("st_checking"))
        self._clash_badge.setObjectName("badge")
        top.addWidget(self._clash_badge)
        top.addStretch()

        self._clash_ctl_btns = {}
        for key, act, ic in [("btn_start", "start", "play"), ("btn_stop", "stop", "stop"), ("btn_restart", "restart", "refresh")]:
            b = self._bind(_make_btn(self._t(key), "btn", ic, "dim", height=28, mode=self._theme_mode), key)
            b.setEnabled(False)
            b.clicked.connect(lambda _, a=act: self._clash_service_action(a))
            self._clash_ctl_btns[act] = b
            top.addWidget(b)
        v1.addLayout(top)

        g = QGridLayout()
        g.setHorizontalSpacing(18)
        g.setVerticalSpacing(6)
        self._clash_ver_val = self._kv_row(g, 0, 0, "kv_core_port")
        self._clash_node_val = self._kv_row(g, 0, 2, "kv_active_exit")
        self._clash_conn_val = self._kv_row(g, 1, 0, "kv_traffic")
        self._clash_sub_val = self._kv_row(g, 1, 2, "kv_sub")
        g.setColumnStretch(1, 1)
        g.setColumnStretch(3, 1)
        v1.addLayout(g)
        root.addWidget(c1)

        c2, v2 = self._make_card("clash_card_route")
        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        mlbl = self._bind(QLabel(self._t("lbl_mode")), "lbl_mode")
        mlbl.setObjectName("kv_key")
        mode_row.addWidget(mlbl)
        self._clash_mode_btns = {}
        for m in ("rule", "global", "direct"):
            mk = f"mode_{m}"
            b = self._bind(_make_btn(self._t(mk), "btn", height=28, checkable=True, mode=self._theme_mode), mk)
            b.setMinimumWidth(68)
            b.clicked.connect(lambda _, mode=m: self._clash_set_mode(mode))
            self._clash_mode_btns[m] = b
            mode_row.addWidget(b)
        mode_row.addStretch()

        gui_btn = self._bind(_make_btn(self._t("btn_open_verge"), "btn", "external", "muted", height=28, mode=self._theme_mode), "btn_open_verge")
        gui_btn.clicked.connect(self._clash_launch_gui)
        mode_row.addWidget(gui_btn)
        v2.addLayout(mode_row)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(8)
        self._clash_group_combo = QComboBox()
        self._clash_group_combo.setMinimumWidth(140)
        self._clash_group_combo.setFixedHeight(32)
        self._clash_group_combo.currentTextChanged.connect(self._on_clash_group_changed)
        sel_row.addWidget(self._clash_group_combo)

        self._clash_node_combo = QComboBox()
        self._clash_node_combo.setFixedHeight(32)
        sel_row.addWidget(self._clash_node_combo, 1)

        apply_node_btn = self._bind(_make_btn(self._t("btn_apply_node"), "btn_green", "zap", "emerald", height=32, mode=self._theme_mode), "btn_apply_node")
        apply_node_btn.clicked.connect(self._clash_apply_node)
        self._clash_apply_btn = apply_node_btn
        sel_row.addWidget(apply_node_btn)
        v2.addLayout(sel_row)
        root.addWidget(c2)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        test_btn = self._bind(_make_btn(self._t("btn_test_proxy"), "btn_green", "zap", "emerald", height=30, mode=self._theme_mode), "btn_test_proxy")
        test_btn.clicked.connect(self._clash_test)
        self._clash_test_btn = test_btn
        act_row.addWidget(test_btn)

        reload_btn = self._bind(_make_btn(self._t("btn_reload_yaml"), "btn", "refresh", "muted", height=30, mode=self._theme_mode), "btn_reload_yaml")
        reload_btn.clicked.connect(self._clash_reload)
        self._clash_reload_btn = reload_btn
        act_row.addWidget(reload_btn)

        flush_btn = self._bind(_make_btn(self._t("btn_flush_cache"), "btn", "broom", "muted", height=30, mode=self._theme_mode), "btn_flush_cache")
        flush_btn.clicked.connect(self._clash_flush)
        self._clash_flush_btn = flush_btn
        act_row.addWidget(flush_btn)

        logs_btn = self._bind(_make_btn(self._t("btn_logs"), "btn", "terminal", "muted", height=30, mode=self._theme_mode), "btn_logs")
        logs_btn.clicked.connect(
            lambda: OpsLogsDialog(
                "Clash Logs (verge-mihomo)", self.ops.clash.get_logs, self, theme_watcher=self._theme_watcher, i18n=self._i18n
            ).exec()
        )
        act_row.addWidget(logs_btn)
        act_row.addStretch()
        root.addLayout(act_row)

        wrap, self._clash_console = _make_console(self._i18n, "ph_clash")
        self._consoles.append((wrap, self._clash_console))
        root.addWidget(wrap, 1)
        return w

    def _refresh_clash(self):
        if "clash" in self._refresh_inflight:
            return
        self._refresh_inflight.add("clash")
        def work():
            try:
                st = self.ops.clash.get_status()
                if not self._closed:
                    _safe_emit(self._clash_relay, "got", st)
            finally:
                self._refresh_inflight.discard("clash")
        Thread(target=work, daemon=True).start()

    def _apply_clash(self, st):
        if self._closed:
            return
        self._last_clash = st
        if st.get("active"):
            m_lbl = self._t(f"mode_{st['mode']}") if st["mode"] in ("rule", "global", "direct") else st["mode"]
            badge_txt = f"●  {m_lbl} · :{st['mixed_port']} · {st['primary_now']}"
        else:
            badge_txt = f"●  {self._t('st_stopped')}"
        _set_badge(self._clash_badge, badge_txt, st["state"])
        self._clash_ver_val.setText(f"{st['version']} · 127.0.0.1:{st['mixed_port']}")
        self._clash_node_val.setText(st["resolved_node"] or "--")
        self._clash_conn_val.setText(f"{st['conns']} · ↓{st['download']} ↑{st['upload']}")
        sub_txt = "  |  ".join(st.get("sub_info") or []) or "--"
        self._clash_sub_val.setText(sub_txt)

        cl_running = bool(st.get("active"))
        for m, btn in self._clash_mode_btns.items():
            btn.blockSignals(True)
            btn.setEnabled(cl_running)
            btn.setChecked(cl_running and m == st["mode"])
            btn.blockSignals(False)

        sync_service_buttons(
            self._clash_ctl_btns["start"], self._clash_ctl_btns["stop"], self._clash_ctl_btns["restart"],
            st["state"], mode=self._theme_mode, busy=("clash" in self._svc_busy), compact=False,
        )
        _set_btn_style(self._clash_apply_btn, "btn_green" if cl_running else "btn", cl_running, "zap", "emerald", 12, self._theme_mode)
        _set_btn_style(self._clash_test_btn, "btn_green" if cl_running else "btn", cl_running, "zap", "emerald", 12, self._theme_mode)
        _set_btn_style(self._clash_reload_btn, "btn", cl_running, "refresh", "muted", 12, self._theme_mode)
        _set_btn_style(self._clash_flush_btn, "btn", cl_running, "broom", "muted", 12, self._theme_mode)

        selectors = st.get("selectors") or {}
        if selectors and not self._clash_group_combo.view().isVisible() and not self._clash_node_combo.view().isVisible():
            prev_group = self._clash_group_combo.currentText()
            self._clash_selectors = selectors
            groups = sorted(selectors.keys(), key=lambda k: (0 if k == st["primary_group"] else 1, k))
            cur_groups = [self._clash_group_combo.itemText(i) for i in range(self._clash_group_combo.count())]
            if cur_groups != groups:
                self._clash_group_combo.blockSignals(True)
                self._clash_group_combo.clear()
                for g in groups:
                    self._clash_group_combo.addItem(g)
                target_g = prev_group if prev_group in selectors else (st["primary_group"] or groups[0])
                self._clash_group_combo.setCurrentText(target_g)
                self._clash_group_combo.blockSignals(False)
                self._populate_clash_nodes(target_g)
            else:
                self._populate_clash_nodes(prev_group or st["primary_group"] or groups[0])

    def _on_clash_group_changed(self, group):
        self._populate_clash_nodes(group)

    def _populate_clash_nodes(self, group):
        meta = self._clash_selectors.get(group)
        if not meta or self._clash_node_combo.view().isVisible():
            return
        cur_now = meta.get("now", "")
        nodes = meta.get("all") or []
        existing = [self._clash_node_combo.itemText(i) for i in range(self._clash_node_combo.count())]
        self._clash_node_combo.blockSignals(True)
        if existing != nodes:
            self._clash_node_combo.clear()
            for n in nodes:
                self._clash_node_combo.addItem(n)
        if cur_now in nodes and self._clash_node_combo.currentText() != cur_now:
            self._clash_node_combo.setCurrentText(cur_now)
        self._clash_node_combo.blockSignals(False)

    def _clash_service_action(self, act):
        if "clash" in self._svc_busy:
            return
        self._svc_busy.add("clash")
        sync_service_buttons(
            self._clash_ctl_btns["start"], self._clash_ctl_btns["stop"], self._clash_ctl_btns["restart"],
            (self._last_clash or {}).get("state", "stopped"), mode=self._theme_mode, busy=True, compact=False,
        )
        self._clash_console.setPlainText(f"sudo systemctl {act} verge-mihomo.service…")
        def work():
            ok, err = False, "unknown error"
            try:
                ok, err = self.ops.clash.service_action(act)
            except Exception as e:
                err = str(e)
            finally:
                self._svc_busy.discard("clash")
            if not self._closed:
                _safe_emit(self._clash_out_relay, "done", ok, f"verge-mihomo {act}: {'OK' if ok else err}")
                _safe_emit(self._clash_relay, "got", self.ops.clash.get_status())
        Thread(target=work, daemon=True).start()

    def _clash_set_mode(self, mode):
        def work():
            ok, err = self.ops.clash.set_mode(mode)
            if not self._closed:
                _safe_emit(self._clash_out_relay, "done", ok, f"Mode -> {mode.title()}" if ok else err)
                _safe_emit(self._clash_relay, "got", self.ops.clash.get_status())
        Thread(target=work, daemon=True).start()

    def _clash_apply_node(self):
        group = self._clash_group_combo.currentText()
        node = self._clash_node_combo.currentText()
        if not group or not node:
            return
        def work():
            ok, err = self.ops.clash.select_proxy(group, node)
            if not self._closed:
                _safe_emit(self._clash_out_relay, "done", ok, f"[{group}] -> {node}" if ok else err)
                _safe_emit(self._clash_relay, "got", self.ops.clash.get_status())
        Thread(target=work, daemon=True).start()

    def _clash_reload(self):
        self._clash_console.setPlainText("Hot-reloading clash-verge.yaml…")
        def work():
            ok, err = self.ops.clash.reload_config()
            if not self._closed:
                _safe_emit(self._clash_out_relay, "done", ok, "Config reloaded cleanly." if ok else f"Reload failed: {err}")
                _safe_emit(self._clash_relay, "got", self.ops.clash.get_status())
        Thread(target=work, daemon=True).start()

    def _clash_flush(self):
        self._clash_console.setPlainText("Flushing DNS/FakeIP caches & resetting connections…")
        def work():
            ok, msg = self.ops.clash.flush_caches_and_conns()
            if not self._closed:
                _safe_emit(self._clash_out_relay, "done", ok, msg)
                _safe_emit(self._clash_relay, "got", self.ops.clash.get_status())
        Thread(target=work, daemon=True).start()

    def _clash_test(self):
        self._clash_console.setPlainText("Testing https://www.gstatic.com/generate_204 via Clash proxy…")
        def work():
            ok, msg = self.ops.clash.test_connectivity()
            if not self._closed:
                _safe_emit(self._clash_out_relay, "done", ok, msg)
        Thread(target=work, daemon=True).start()

    def _clash_launch_gui(self):
        _, msg = self.ops.clash.launch_gui()
        self._clash_console.setPlainText(msg)

    def _on_clash_output(self, _ok, txt):
        if not self._closed:
            self._clash_console.setPlainText(txt)

    # ------------------------------------------------------------------
    # Optional TAB: NodeBabyLink Mesh
    # ------------------------------------------------------------------
    def _build_nb_tab(self):
        w = QWidget()
        root = QVBoxLayout(w)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        c1, v1 = self._make_card("nb_card_srv")
        top = QHBoxLayout()
        top.setSpacing(8)
        self._nb_badge = QLabel(self._t("st_checking"))
        self._nb_badge.setObjectName("badge")
        top.addWidget(self._nb_badge)
        top.addStretch()

        self._nb_ctl_btns = {}
        for key, act, ic in [("btn_start", "start", "play"), ("btn_stop", "stop", "stop"), ("btn_restart", "restart", "refresh")]:
            b = self._bind(_make_btn(self._t(key), "btn", ic, "dim", height=28, mode=self._theme_mode), key)
            b.setEnabled(False)
            b.clicked.connect(lambda _, a=act: self._nb_service_action(a))
            self._nb_ctl_btns[act] = b
            top.addWidget(b)
        v1.addLayout(top)

        g = QGridLayout()
        g.setHorizontalSpacing(18)
        g.setVerticalSpacing(6)
        self._nb_peer_val = self._kv_row(g, 0, 0, "kv_peerid")
        self._nb_ip_val = self._kv_row(g, 0, 2, "kv_mesh_ip")
        self._nb_sip_val = self._kv_row(g, 1, 0, "kv_signaling")
        self._nb_ver_val = self._kv_row(g, 1, 2, "kv_version")
        g.setColumnStretch(1, 1)
        g.setColumnStretch(3, 1)
        v1.addLayout(g)
        root.addWidget(c1)

        self._nb_warn_banner = self._bind(QLabel(self._t("nb_warn_frozen")), "nb_warn_frozen")
        self._nb_warn_banner.setObjectName("warn_banner")
        self._nb_warn_banner.setWordWrap(True)
        self._nb_warn_banner.setVisible(False)
        root.addWidget(self._nb_warn_banner)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        test_btn = self._bind(_make_btn(self._t("btn_probe_peers"), "btn_green", "zap", "emerald", height=30, mode=self._theme_mode), "btn_probe_peers")
        test_btn.clicked.connect(self._nb_test_peers)
        self._nb_test_btn = test_btn
        act_row.addWidget(test_btn)

        logs_btn = self._bind(_make_btn(self._t("btn_clean_logs"), "btn", "terminal", "muted", height=30, mode=self._theme_mode), "btn_clean_logs")
        logs_btn.clicked.connect(
            lambda: OpsLogsDialog(
                self._t("logs_nb_title"), self.ops.nblink.get_logs, self, theme_watcher=self._theme_watcher, i18n=self._i18n
            ).exec()
        )
        act_row.addWidget(logs_btn)
        act_row.addStretch()
        root.addLayout(act_row)

        wrap, self._nb_console = _make_console(self._i18n, "ph_nb")
        self._consoles.append((wrap, self._nb_console))
        root.addWidget(wrap, 1)
        return w

    def _refresh_nb(self):
        if "nb" in self._refresh_inflight:
            return
        self._refresh_inflight.add("nb")
        def work():
            try:
                st = self.ops.nblink.get_status()
                if not self._closed:
                    _safe_emit(self._nb_relay, "got", st)
            finally:
                self._refresh_inflight.discard("nb")
        Thread(target=work, daemon=True).start()

    def _apply_nb(self, st):
        if self._closed:
            return
        self._last_nb = st
        if st["state"] == "warning":
            btxt = f"●  {self._t('st_frozen')} · {st['vpn_ip']}"
        elif st["state"] == "serving":
            btxt = f"●  {self._t('st_online')} · {st['vpn_ip']}"
        else:
            btxt = f"●  {self._t('st_stopped')}"
        _set_badge(self._nb_badge, btxt, st["state"])
        self._nb_peer_val.setText(st["peerid"])
        self._nb_ip_val.setText(f"{st['vpn_ip']}  ({st['peer_count']} {self._t('unit_peers')})")
        self._nb_sip_val.setText(f"{st['sip_msg']} · {st['sip_addr']}")
        self._nb_ver_val.setText(st["version"])
        self._nb_warn_banner.setVisible(bool(st.get("frozen")))
        sync_service_buttons(
            self._nb_ctl_btns["start"], self._nb_ctl_btns["stop"], self._nb_ctl_btns["restart"],
            st["state"], mode=self._theme_mode, busy=("nblink" in self._svc_busy), compact=False,
        )
        nb_running = st["state"] in ("serving", "warning", "loading")
        _set_btn_style(self._nb_test_btn, "btn_green" if nb_running else "btn", nb_running, "zap", "emerald", 12, self._theme_mode)

    def _nb_service_action(self, act):
        if "nblink" in self._svc_busy:
            return
        self._svc_busy.add("nblink")
        sync_service_buttons(
            self._nb_ctl_btns["start"], self._nb_ctl_btns["stop"], self._nb_ctl_btns["restart"],
            (self._last_nb or {}).get("state", "stopped"), mode=self._theme_mode, busy=True, compact=False,
        )
        self._nb_console.setPlainText(f"sudo systemctl {act} owjdxb.service…")
        def work():
            ok, err = False, "unknown error"
            try:
                ok, err = self.ops.nblink.service_action(act)
            except Exception as e:
                err = str(e)
            finally:
                self._svc_busy.discard("nblink")
            if not self._closed:
                _safe_emit(self._nb_out_relay, "done", ok, f"owjdxb {act}: {'OK' if ok else err}")
                _safe_emit(self._nb_relay, "got", self.ops.nblink.get_status())
        Thread(target=work, daemon=True).start()

    def _nb_test_peers(self):
        self._nb_console.setPlainText(self._t("msg_probing_peers"))
        def work():
            ok, txt = self.ops.nblink.test_peers()
            if not self._closed:
                _safe_emit(self._nb_out_relay, "done", ok, txt)
                _safe_emit(self._nb_relay, "got", self.ops.nblink.get_status())
        Thread(target=work, daemon=True).start()

    def _on_nb_output(self, _ok, txt):
        if not self._closed:
            self._nb_console.setPlainText(txt)

    # ------------------------------------------------------------------
    # Final TAB: System Ops
    # ------------------------------------------------------------------
    def _build_sys_tab(self):
        w = QWidget()
        root = QVBoxLayout(w)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        c1, v1 = self._make_card("sys_card_srv")
        g = QGridLayout()
        g.setHorizontalSpacing(18)
        g.setVerticalSpacing(6)
        self._sys_kern_val = self._kv_row(g, 0, 0, "kv_kernel")
        self._sys_swap_val = self._kv_row(g, 0, 2, "kv_swap")
        self._sys_mem_val = self._kv_row(g, 1, 0, "kv_memory")
        g.setColumnStretch(1, 1)
        g.setColumnStretch(3, 1)
        v1.addLayout(g)

        self._sys_svc_rows = {}
        self._sys_svc_lbls = {}
        for unit, label_en, label_zh in self.ops.sysops._service_entries():
            row = QHBoxLayout()
            row.setSpacing(8)
            badge = QLabel("…")
            badge.setObjectName("badge")
            badge.setFixedWidth(82)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_txt = label_zh if self._i18n.lang == "zh" else label_en
            lbl = QLabel(lbl_txt)
            lbl.setObjectName("kv_val")
            row.addWidget(badge)
            row.addWidget(lbl, 1)

            log_b = self._bind(_make_btn(self._t("btn_logs"), "btn", "terminal", "muted", height=26, mode=self._theme_mode), "btn_logs")
            log_b.clicked.connect(
                lambda _, u=unit, l_en=label_en, l_zh=label_zh: OpsLogsDialog(
                    f"{self._t('btn_logs')} — {l_zh if self._i18n.lang == 'zh' else l_en}",
                    lambda: self.ops.sysops.get_user_service_logs(u),
                    self,
                    theme_watcher=self._theme_watcher,
                    i18n=self._i18n,
                ).exec()
            )
            row.addWidget(log_b)

            rst_b = self._bind(_make_btn(self._t("btn_restart"), "btn", "refresh", "muted", height=26, mode=self._theme_mode), "btn_restart")
            rst_b.clicked.connect(lambda _, u=unit: self._sys_restart_unit(u))
            row.addWidget(rst_b)
            v1.addLayout(row)
            self._sys_svc_rows[unit] = badge
            self._sys_svc_lbls[unit] = lbl
        root.addWidget(c1)

        act_row = QHBoxLayout()
        diag_btn = self._bind(_make_btn(self._t("btn_full_health"), "btn_green", "shield", "emerald", height=30, mode=self._theme_mode), "btn_full_health")
        diag_btn.clicked.connect(self._sys_run_health)
        act_row.addWidget(diag_btn)
        act_row.addStretch()
        root.addLayout(act_row)

        wrap, self._sys_console = _make_console(self._i18n, "ph_sys")
        self._consoles.append((wrap, self._sys_console))
        root.addWidget(wrap, 1)
        return w

    def _refresh_sys(self):
        if "sys" in self._refresh_inflight:
            return
        self._refresh_inflight.add("sys")
        def work():
            try:
                st = self.ops.sysops.get_status()
                if not self._closed:
                    _safe_emit(self._sys_relay, "got", st)
            finally:
                self._refresh_inflight.discard("sys")
        Thread(target=work, daemon=True).start()

    def _apply_sys(self, st):
        if self._closed:
            return
        self._last_sys = st
        self._sys_kern_val.setText(st["kernel"])
        mem_txt = st["memory"]
        if self._i18n.lang == "zh":
            mem_txt = mem_txt.replace("avail ", "可用 ")
        self._sys_mem_val.setText(mem_txt)
        self._sys_swap_val.setText(st["swap"])
        for svc in st.get("services") or []:
            badge = self._sys_svc_rows.get(svc["unit"])
            if badge:
                if svc["active"]:
                    st_txt = self._t("st_serving")
                elif svc["status"] == "failed":
                    st_txt = self._t("st_error")
                else:
                    st_txt = self._t("st_stopped")
                _set_badge(badge, st_txt, "serving" if svc["active"] else "stopped")

    def _sys_restart_unit(self, unit):
        self._sys_console.setPlainText(f"Restarting {unit}…")
        def work():
            ok, err = self.ops.sysops.restart_user_service(unit)
            if not self._closed:
                _safe_emit(self._sys_out_relay, "got", f"{unit}: {'restarted OK' if ok else 'failed: ' + err}")
                _safe_emit(self._sys_relay, "got", self.ops.sysops.get_status())
        Thread(target=work, daemon=True).start()

    def _sys_run_health(self):
        self._sys_console.setPlainText("Running health check…")
        def work():
            txt = self.ops.sysops.run_health_check()
            if not self._closed:
                _safe_emit(self._sys_out_relay, "got", txt)
        Thread(target=work, daemon=True).start()

    def _on_sys_output(self, txt):
        if not self._closed:
            self._sys_console.setPlainText(txt)

    # ------------------------------------------------------------------
    # Refresh dispatch
    # ------------------------------------------------------------------
    def _refresh_current_tab(self):
        if self._closed:
            return
        idx = self.tabs.currentIndex()
        if not (0 <= idx < len(self._tab_specs)):
            return
        tid = self._tab_specs[idx][0]
        if tid == "router":
            self._refresh_router_muse()
        elif tid == "jev":
            self._refresh_jev()
        elif tid == "clash":
            self._refresh_clash()
        elif tid == "nblink":
            self._refresh_nb()
        elif tid == "sys":
            self._refresh_sys()

    def _refresh_all(self):
        tab_ids = {spec[0] for spec in self._tab_specs}
        self._refresh_router_muse()
        self._refresh_jev()
        if "clash" in tab_ids:
            self._refresh_clash()
        if "nblink" in tab_ids:
            self._refresh_nb()
        self._refresh_sys()
