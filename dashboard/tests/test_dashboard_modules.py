#!/usr/bin/env python3
"""Headless unit tests for Strix Halo Command Center modules (runs in CI without X11/Wayland/hardware)."""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

# Ensure Qt runs offscreen if imported in CI
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

DASHBOARD_SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(DASHBOARD_SRC))

from modules.config import ConfigManager
from modules.llm_controller import LLMController, _safe_port_env as _llm_safe_port_env
from modules.ops_controller import (
    ClashController,
    JevController,
    MiniSkydiveController,
    MuseController,
    NodeBabyLinkController,
    OpsManager,
    RouterController,
    _default_muse_slots_dir,
    _safe_port_env,
)
from modules.power_controller import PowerController


class DummyNotifier:
    def __init__(self):
        self.events = []

    def notify(self, title, message, icon_type="info", duration=4000, urgency="normal"):
        self.events.append(("notify", title, message, icon_type))

    def notify_error(self, title, message, hint=""):
        self.events.append(("error", title, message, hint))

    def notify_profile_change(self, profile, power_info=""):
        self.events.append(("profile", profile, power_info))


class TestConfigManager(unittest.TestCase):
    def test_loads_user_override_safely(self):
        with tempfile.TemporaryDirectory() as td:
            user_cfg = Path(td) / "tray.conf"
            user_cfg.write_text('# comment\nAPP_NAME="My Z13 Center"\nDEVICE_LABEL=\'ROG Z13\'\n', encoding="utf-8")
            cfg = ConfigManager.__new__(ConfigManager)
            cfg.config_file = Path(td) / "missing.conf"
            cfg.user_config_file = user_cfg
            cfg.app_name = "Default"
            cfg.device_label = "Default"
            cfg.load_config()
            self.assertEqual(cfg.get_app_name(), "My Z13 Center")
            self.assertEqual(cfg.get_device_label(), "ROG Z13")


class TestJevEnvParsing(unittest.TestCase):
    def test_read_env_handles_empty_port_and_inline_comments(self):
        with tempfile.TemporaryDirectory() as td:
            ef = Path(td) / "flm-decision.env"
            ef.write_text(
                "# comment\n"
                "MODEL=d3:mini # inline comment\n"
                'HOST="127.0.0.1" # quoted with comment\n'
                "PORT=\n"
                "PMODE=turbo\n",
                encoding="utf-8",
            )
            jev = JevController(DummyNotifier())
            jev.ENV_FILE = ef
            cfg = jev.read_env()
            self.assertEqual(cfg["MODEL"], "d3:mini")
            self.assertEqual(cfg["HOST"], "127.0.0.1")
            self.assertEqual(cfg["PORT"], str(jev.DEFAULT_PORT))
            self.assertEqual(jev._safe_port("not-a-number", 52625), 52625)
            self.assertEqual(jev._safe_port("52626", 52625), 52626)


class TestPowerControllerBatteryGuard(unittest.TestCase):
    def test_batt_ai_guard_works_without_auto_profile_switch(self):
        n = DummyNotifier()
        fake_llm = mock.MagicMock()
        fake_llm.available = True
        fake_llm.is_running.return_value = True
        fake_muse = mock.MagicMock()
        fake_muse.is_active.return_value = True
        fake_skydive = mock.MagicMock()
        fake_skydive.is_active.return_value = True

        with mock.patch.object(PowerController, "check_available", return_value=False), \
             mock.patch.object(PowerController, "_load_auto_config", return_value=None), \
             mock.patch.object(PowerController, "_read_current_profile", return_value="balanced"):
            pc = PowerController(n, llm_ctrl=fake_llm, muse_ctrl=fake_muse, skydive_ctrl=fake_skydive)
            pc._auto_enabled = False
            pc._auto_stop_llm = True
            pc._last_plugged = True

            with mock.patch.object(pc, "get_battery_info", return_value={"plugged": False}), \
                 mock.patch.object(pc, "set_profile") as mock_set_prof:
                pc.check_auto_switch()
                # Must NOT switch profile when _auto_enabled=False, MUST stop LLMs + MiniSkydive when _auto_stop_llm=True
                mock_set_prof.assert_not_called()

            # Wait briefly for daemon stop threads
            for _ in range(20):
                if fake_llm.stop.called and fake_muse.service_action.called and fake_skydive.service_action.called:
                    break
                threading.Event().wait(0.05)
            fake_llm.stop.assert_called_once()
            fake_muse.service_action.assert_called_once_with("stop")
            fake_skydive.service_action.assert_called_once_with("stop")

    def test_custom_z13ctl_ac_profile_preserved_and_applied(self):
        n = DummyNotifier()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "auto.conf"
            prof_cache = root / "tray-profile.conf"
            state_file = root / "state.json"
            cfg.write_text(
                'AUTO_SWITCH=1\nAC_PROFILE="ai-75w-uv25" # tuned\nBATTERY_PROFILE=quiet\n',
                encoding="utf-8",
            )
            state_file.write_text(
                '{"profile":"ai-75w-uv25","custom_profiles":{"ai-75w-uv25":{"tdp":{"pl1_spl":75,"pl2_sppt":90,"fppt":93},"undervolt":{"cpu_co":-25}}}}\n',
                encoding="utf-8",
            )
            with mock.patch("modules.power_controller._AUTO_CONFIG_FILE", cfg), \
                 mock.patch("modules.power_controller._PROFILE_CACHE_FILE", prof_cache), \
                 mock.patch("modules.power_controller._Z13CTL_STATE_FILE", state_file), \
                 mock.patch.object(PowerController, "check_available", return_value=True):
                pc = PowerController(n)
                self.assertEqual(pc._ac_profile, "ai-75w-uv25")
                self.assertEqual(pc.current_profile, "ai-75w-uv25")
                self.assertIn("ai-75w-uv25", pc.list_custom_profiles())

                # Verify PPD runs BEFORE z13ctl profile --set for custom profiles
                call_order = []
                ok_res = mock.MagicMock(returncode=0, stdout="Profile set", stderr="")
                def fake_ppd(prof, target=None):
                    call_order.append(("ppd", prof, target))
                    return True
                def fake_z13(cmd, timeout=20):
                    call_order.append(("z13", cmd))
                    return ok_res
                with mock.patch.object(pc, "_apply_platform_profile", side_effect=fake_ppd), \
                     mock.patch.object(pc, "_run_z13ctl", side_effect=fake_z13):
                    self.assertTrue(pc.set_profile("ai-75w-uv25"))
                self.assertEqual(call_order, [
                    ("ppd", "ai-75w-uv25", "performance"),
                    ("z13", ["z13ctl", "profile", "--set", "ai-75w-uv25"]),
                ])
                self.assertEqual(prof_cache.read_text(encoding="utf-8").strip(), "ai-75w-uv25")

                # Verify quiet maps to power-saver (not balanced!)
                call_order.clear()
                with mock.patch.object(pc, "_apply_platform_profile", side_effect=fake_ppd), \
                     mock.patch.object(pc, "_run_z13ctl", side_effect=fake_z13):
                    self.assertTrue(pc.set_profile("quiet"))
                self.assertEqual(call_order[0], ("z13", ["z13ctl", "profile", "--set", "quiet"]))
                self.assertEqual(call_order[1], ("ppd", "quiet", None))
                from modules.power_controller import _PPD_TARGETS
                self.assertEqual(_PPD_TARGETS["quiet"], "power-saver")

                # Verify custom profile with pl1=75 reads back as "custom" (not "performance")
                state_file.write_text('{"profile":"custom"}\n', encoding="utf-8")
                with mock.patch("modules.power_controller._read_int", side_effect=[75, 90, 93]):
                    self.assertEqual(pc._read_current_profile(), "custom")

                # Verify stock firmware "performance" with pl1=70 stays "performance" (not "gaming")
                state_file.write_text('{"profile":"performance"}\n', encoding="utf-8")
                with mock.patch("modules.power_controller._read_int", side_effect=[70, 86, 86]):
                    self.assertEqual(pc._read_current_profile(), "performance")


class TestOptionalServicesHiddenWhenUninstalled(unittest.TestCase):
    def test_ops_manager_skips_uninstalled_clash_and_nblink(self):
        n = DummyNotifier()
        ops = OpsManager(n)
        with mock.patch.object(ops.clash, "is_installed", return_value=False), \
             mock.patch.object(ops.nblink, "is_installed", return_value=False), \
             mock.patch.object(ops.skydive, "is_installed", return_value=False), \
             mock.patch.object(ops.clash, "get_status") as m_cl, \
             mock.patch.object(ops.nblink, "get_status") as m_nb, \
             mock.patch.object(ops.skydive, "get_status") as m_sk, \
             mock.patch.object(ops.router, "get_status", return_value={"state": "not_installed"}), \
             mock.patch.object(ops.muse, "get_status", return_value={"state": "not_installed"}), \
             mock.patch.object(ops.jev, "get_status", return_value={"state": "not_installed"}):
            summary = ops.get_compact_summary()
            m_cl.assert_not_called()
            m_nb.assert_not_called()
            m_sk.assert_not_called()
            self.assertEqual(summary["skydive"]["state"], "not_installed")
            self.assertEqual(summary["clash"]["state"], "not_installed")
            self.assertEqual(summary["nblink"]["state"], "not_installed")


class TestLLMControllerNoDocker(unittest.TestCase):
    def test_no_spurious_sudo_when_docker_absent(self):
        n = DummyNotifier()
        with mock.patch("modules.llm_controller.shutil.which", return_value=None), \
             mock.patch("modules.llm_controller.subprocess.run") as mock_run:
            llm = LLMController(n)
            self.assertFalse(llm.available)
            self.assertFalse(llm.is_running())
            mock_run.assert_not_called()


class TestMuseSlotsDirResolution(unittest.TestCase):
    def test_reads_config_from_env_file_dynamically(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            custom_slots = root / "custom-slots"
            custom_slots.mkdir()
            (custom_slots / "s0.bin").write_bytes(b"x" * 1024)
            cfg = root / "osmos.json"
            cfg.write_text(f'{{"slots": "{custom_slots}"}}\n', encoding="utf-8")
            ef = root / "osmos-muse.env"
            ef.write_text(f'CONFIG="{cfg}" # override\n', encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("Z13_MUSE_SLOTS_DIR", None)
                mc = MuseController(DummyNotifier())
                mc.ENV_FILE = ef
                self.assertEqual(mc._slots_dir(), custom_slots)
                self.assertGreater(mc._disk_slots_gib(), 0.0)

    def test_reads_object_shaped_slots_dir_and_export_env(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "models" / "muse-glimmer-1.5-int4"
            cfg_dir.mkdir(parents=True)
            cfg = cfg_dir / "osmos.json"
            cfg.write_text('{"slots": {"cap": 16, "dir": "kv-slots"}}\n', encoding="utf-8")
            # Without osmos-muse.env, should still inspect default osmos.json
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("Z13_MUSE_SLOTS_DIR", None)
                missing_env = root / "missing.env"
                self.assertEqual(_default_muse_slots_dir(missing_env, home=root), cfg_dir / "kv-slots")
            # With export prefix + dynamic PORT in osmos-muse.env
            ef = root / "osmos-muse.env"
            ef.write_text(f'export CONFIG="{cfg}" # comment\nexport PORT=8181\n', encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("Z13_MUSE_SLOTS_DIR", None)
                mc = MuseController(DummyNotifier())
                mc.ENV_FILE = ef
                self.assertEqual(mc._slots_dir(), cfg_dir / "kv-slots")
                self.assertEqual(mc._port(), 8181)

    def test_safe_port_env_handles_empty_and_invalid(self):
        with mock.patch.dict(os.environ, {"Z13_TEST_PORT": "", "Z13_BAD_PORT": "abc", "Z13_OK_PORT": "9090"}):
            self.assertEqual(_safe_port_env("Z13_TEST_PORT", 8082), 8082)
            self.assertEqual(_safe_port_env("Z13_BAD_PORT", 8081), 8081)
            self.assertEqual(_safe_port_env("Z13_OK_PORT", 8081), 9090)
            self.assertEqual(_llm_safe_port_env("Z13_TEST_PORT", 8080), 8080)

    def test_jev_standalone_serving_when_port_open(self):
        jev = JevController(DummyNotifier())
        with mock.patch.object(jev, "is_installed", return_value=True), \
             mock.patch.object(jev, "is_active", return_value=False), \
             mock.patch("modules.ops_controller._tcp_open", return_value=True), \
             mock.patch.object(jev, "_get_npu_summary", return_value={"ok": True, "fw": "1.0", "cols": "8 cols", "platform": "xdna2"}), \
             mock.patch.object(jev, "list_installed_models", return_value=["d1-omni:2b"]):
            st = jev.get_status()
            self.assertEqual(st["state"], "serving")

    def test_router_dynamic_port_from_env(self):
        with tempfile.TemporaryDirectory() as td:
            ef = Path(td) / "z13-router.env"
            ef.write_text("export Z13_PORT=8282 # custom port\n", encoding="utf-8")
            rc = RouterController(DummyNotifier())
            rc.ENV_FILE = ef
            self.assertEqual(rc._port(), 8282)

    def test_svg_icon_cache_and_memoized_helpers(self):
        from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
        from modules.ui_theme import _SVG_ICON_CACHE, _set_btn_style, clear_svg_icon_cache, svg_icon
        from command_center import _set_pill

        app = QApplication.instance() or QApplication([])
        _ = app
        clear_svg_icon_cache()
        ic1 = svg_icon("zap", "#34D399", 14)
        ic2 = svg_icon("zap", "#34D399", 14)
        self.assertIs(ic1, ic2)
        self.assertEqual(len(_SVG_ICON_CACHE), 1)
        ic3 = svg_icon("zap", "#F43F5E", 14)
        self.assertIsNot(ic1, ic3)
        self.assertEqual(len(_SVG_ICON_CACHE), 2)
        clear_svg_icon_cache()
        self.assertEqual(len(_SVG_ICON_CACHE), 0)

        lbl = QLabel()
        _set_pill(lbl, "Online", "serving")
        with mock.patch.object(lbl, "setText", wraps=lbl.setText) as m_txt, \
             mock.patch.object(lbl, "setProperty", wraps=lbl.setProperty) as m_prop:
            _set_pill(lbl, "Online", "serving")
            m_txt.assert_not_called()
            m_prop.assert_not_called()
            _set_pill(lbl, "Stopped", "stopped")
            m_txt.assert_called_once_with("Stopped")
            m_prop.assert_called_once_with("state", "stopped")

        btn = QPushButton("Test")
        _set_btn_style(btn, "emerald_btn", True, "play", "emerald", 11, "dark")
        with mock.patch.object(btn, "setIcon", wraps=btn.setIcon) as m_ic:
            _set_btn_style(btn, "emerald_btn", True, "play", "emerald", 11, "dark")
            m_ic.assert_not_called()
            _set_btn_style(btn, "emerald_btn", True, "play", "emerald", 11, "light")
            m_ic.assert_called_once()

        # Regression: manual setEnabled(True) must NOT trick memoized _set_btn_style into leaving Restart enabled
        r_btn = QPushButton("Restart")
        _set_btn_style(r_btn, "action_btn", False, "refresh", "sky", 11, "dark")
        self.assertFalse(r_btn.isEnabled())
        r_btn.setEnabled(True)
        _set_btn_style(r_btn, "action_btn", False, "refresh", "sky", 11, "dark")
        self.assertFalse(r_btn.isEnabled())

    def test_on_ops_action_done_preserves_muse_restart_disabled(self):
        import types
        from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
        from command_center import DashboardWindow
        from modules.ui_theme import _set_btn_style

        app = QApplication.instance() or QApplication([])
        _ = app
        stub = types.SimpleNamespace()
        stub._ops_busy = {"muse", "skydive", "router"}
        ms_rst = QPushButton("Restart")
        sky_rst = QPushButton("Restart")
        rtr_rst = QPushButton("Restart")
        _set_btn_style(ms_rst, "action_btn", False, "refresh", "sky", 11, "dark")
        _set_btn_style(sky_rst, "action_btn", False, "refresh", "sky", 11, "dark")
        rtr_rst.setEnabled(False)
        stub._ops_cards = {
            "muse": (QLabel(), QLabel(), ms_rst),
            "skydive": (QLabel(), QLabel(), sky_rst),
            "router": (QLabel(), QLabel(), rtr_rst),
        }
        stub._refresh_ops_state_async = lambda: None
        DashboardWindow._on_ops_action_done(stub, "muse")
        DashboardWindow._on_ops_action_done(stub, "skydive")
        DashboardWindow._on_ops_action_done(stub, "router")
        self.assertFalse(ms_rst.isEnabled())
        self.assertFalse(sky_rst.isEnabled())
        self.assertTrue(rtr_rst.isEnabled())

    def test_single_instance_flock_rejects_second_holder(self):
        from command_center import _acquire_instance_lock

        with tempfile.TemporaryDirectory() as td:
            lp = Path(td) / "cc.lock"
            fh1 = _acquire_instance_lock(lp)
            self.assertIsNotNone(fh1)
            try:
                fh2 = _acquire_instance_lock(lp)
                self.assertIsNone(fh2)
            finally:
                fh1.close()
            fh3 = _acquire_instance_lock(lp)
            self.assertIsNotNone(fh3)
            fh3.close()


class TestMiniSkydiveController(unittest.TestCase):
    def test_status_and_live_mode_env_persistence(self):
        with tempfile.TemporaryDirectory() as td:
            ef = Path(td) / "miniskydive.env"
            ef.write_text("SKYDIVE_PORT=8795\nSKYDIVE_LIVE=0\n", encoding="utf-8")
            ctrl = MiniSkydiveController(DummyNotifier())
            ctrl.ENV_FILE = ef
            self.assertEqual(ctrl._port(), 8795)
            self.assertFalse(ctrl.is_live_env_enabled())

            with mock.patch.object(ctrl, "is_active", return_value=False):
                ok, err = ctrl.set_live_mode(True)
                self.assertTrue(ok, err)
                self.assertTrue(ctrl.is_live_env_enabled())
                self.assertIn("SKYDIVE_PORT=8795", ef.read_text(encoding="utf-8"))
                self.assertEqual(ef.stat().st_mode & 0o777, 0o600)

            with mock.patch.object(ctrl, "is_active", return_value=True), \
                 mock.patch.object(ctrl, "service_action", return_value=(True, "")) as m_act:
                ok, _ = ctrl.set_live_mode(False)
                self.assertTrue(ok)
                self.assertFalse(ctrl.is_live_env_enabled())
                m_act.assert_called_once_with("restart")

            # Failure path: unwritable parent directory returns (False, err) and notifies
            bad_ctrl = MiniSkydiveController(DummyNotifier())
            bad_ctrl.ENV_FILE = Path(td) / "nonexistent_file_as_dir" / "miniskydive.env"
            (Path(td) / "nonexistent_file_as_dir").write_text("blocker", encoding="utf-8")
            ok_bad, err_bad = bad_ctrl.set_live_mode(True)
            self.assertFalse(ok_bad)
            self.assertTrue(err_bad)

            # installed_unit=False reported honestly even when repo dir exists
            with mock.patch.object(ctrl, "is_installed", return_value=True), \
                 mock.patch("modules.ops_controller._unit_installed", return_value=False), \
                 mock.patch("modules.ops_controller._tcp_open", return_value=False):
                st_no_unit = ctrl.get_status()
                self.assertTrue(st_no_unit["installed"])
                self.assertFalse(st_no_unit["installed_unit"])
                self.assertEqual(st_no_unit["state"], "stopped")

            # SystemOpsController respects SKYDIVE_PORT from miniskydive.env
            from modules.ops_controller import SystemOpsController
            sysops = SystemOpsController(DummyNotifier())
            with mock.patch.object(MiniSkydiveController, "ENV_FILE", ef), \
                 mock.patch("modules.ops_controller._unit_installed", return_value=True):
                entries = sysops._service_entries()
                self.assertTrue(any(u == MiniSkydiveController.SERVICE and "8795" in lbl for u, lbl, _ in entries))

            health = {
                "state": "idle",
                "dry_run": True,
                "model": "qwen4-35b-a3b",
                "vad_backend": "silero",
                "asr_mode": "local",
                "permissions": {"capture_backend": "wayland_screencast", "input_backend": "ydotool"},
                "tasks_processed": 2,
                "has_frame": True,
            }
            with mock.patch.object(ctrl, "is_installed", return_value=True), \
                 mock.patch("modules.ops_controller._unit_installed", return_value=True), \
                 mock.patch.object(ctrl, "is_active", return_value=True), \
                 mock.patch.object(ctrl, "_http_json", return_value=(200, health)):
                st = ctrl.get_status()
                self.assertEqual(st["state"], "serving")
                self.assertEqual(st["vad_backend"], "silero")
                self.assertEqual(st["capture_backend"], "wayland_screencast")
                self.assertTrue(st["dry_run"])

    def test_export_live_env_and_no_private_repo_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            ef = Path(td) / "miniskydive.env"
            ef.write_text("export SKYDIVE_LIVE=0\nSKYDIVE_PORT=8790\n", encoding="utf-8")
            ctrl = MiniSkydiveController(DummyNotifier())
            ctrl.ENV_FILE = ef
            with mock.patch.object(ctrl, "is_active", return_value=False):
                ok, err = ctrl.set_live_mode(True)
                self.assertTrue(ok, err)
                txt = ef.read_text(encoding="utf-8")
                self.assertEqual(txt.count("SKYDIVE_LIVE="), 1, txt)
                self.assertIn("SKYDIVE_LIVE=1", txt)
                self.assertTrue(ctrl.is_live_env_enabled())

        ctrl2 = MiniSkydiveController(DummyNotifier())
        with mock.patch.dict(os.environ, {"SKYDIVE_REPO_DIR": ""}, clear=False), \
             mock.patch("modules.ops_controller._unit_installed", return_value=False):
            self.assertIsNone(ctrl2._repo_dir())
            self.assertFalse(ctrl2.is_installed())


if __name__ == "__main__":
    unittest.main(verbosity=2)
