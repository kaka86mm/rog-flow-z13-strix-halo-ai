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
from modules.llm_controller import LLMController
from modules.ops_controller import ClashController, JevController, MuseController, NodeBabyLinkController, OpsManager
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

        with mock.patch.object(PowerController, "check_available", return_value=False), \
             mock.patch.object(PowerController, "_load_auto_config", return_value=None), \
             mock.patch.object(PowerController, "_read_current_profile", return_value="balanced"):
            pc = PowerController(n, llm_ctrl=fake_llm, muse_ctrl=fake_muse)
            pc._auto_enabled = False
            pc._auto_stop_llm = True
            pc._last_plugged = True

            with mock.patch.object(pc, "get_battery_info", return_value={"plugged": False}), \
                 mock.patch.object(pc, "set_profile") as mock_set_prof:
                pc.check_auto_switch()
                # Must NOT switch profile when _auto_enabled=False, MUST stop LLMs when _auto_stop_llm=True
                mock_set_prof.assert_not_called()

            # Wait briefly for daemon stop threads
            for _ in range(20):
                if fake_llm.stop.called and fake_muse.service_action.called:
                    break
                threading.Event().wait(0.05)
            fake_llm.stop.assert_called_once()
            fake_muse.service_action.assert_called_once_with("stop")


class TestOptionalServicesHiddenWhenUninstalled(unittest.TestCase):
    def test_ops_manager_skips_uninstalled_clash_and_nblink(self):
        n = DummyNotifier()
        ops = OpsManager(n)
        with mock.patch.object(ops.clash, "is_installed", return_value=False), \
             mock.patch.object(ops.nblink, "is_installed", return_value=False), \
             mock.patch.object(ops.clash, "get_status") as m_cl, \
             mock.patch.object(ops.nblink, "get_status") as m_nb, \
             mock.patch.object(ops.router, "get_status", return_value={"state": "not_installed"}), \
             mock.patch.object(ops.muse, "get_status", return_value={"state": "not_installed"}), \
             mock.patch.object(ops.jev, "get_status", return_value={"state": "not_installed"}):
            summary = ops.get_compact_summary()
            m_cl.assert_not_called()
            m_nb.assert_not_called()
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
