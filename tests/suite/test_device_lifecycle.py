#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_device_lifecycle.py
# Description: Behaviour tests for the Indigo device, trigger and pause-variable plumbing
#              that no test covered before the split of plugin.py (Fable's stage 11
#              audit): deviceStartComm seeds a device, triggerStartProcessing stores the
#              trigger, startup creates the pause variable, _trigger_event fires only
#              matching triggers, _find_device skips disabled devices, happyHourTokens is
#              seeded -1 (not reported), and a paused variable is read as paused.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

import _tmpdirs

# ---- Mock the Indigo runtime + pymodbus so plugin.py imports standalone ----
_indigo = types.ModuleType("indigo")


class _PluginBase:
    class StopThread(Exception):   # plugin.py re-raises it on shutdown
        pass

    def __init__(self, *a, **k):
        pass


_indigo.PluginBase = _PluginBase
_indigo.Dict = dict
_indigo.List = list
for _attr in ("kStateImageSel", "server", "devices", "variables", "variable", "kDeviceAction",
              "kDimmerRelayAction", "kSensorAction", "kUniversalAction", "activePlugin",
              "trigger"):
    setattr(_indigo, _attr, MagicMock())
sys.modules.setdefault("indigo", _indigo)

_pm = MagicMock()
sys.modules.setdefault("pymodbus", _pm)
sys.modules.setdefault("pymodbus.client", sys.modules["pymodbus"].client)
sys.modules.setdefault("pymodbus.exceptions", sys.modules["pymodbus"].exceptions)
sys.modules.setdefault("requests", MagicMock())

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))
import plugin   # noqa: E402


class _Devices(dict):
    """indigo.devices: `devices[id]` and `devices.iter("self")`."""

    def iter(self, _filter=None):
        return iter(list(self.values()))


class _Vars(dict):
    """indigo.variables: `name in vars` and `vars[name].value`."""

    def __getitem__(self, k):
        return types.SimpleNamespace(value=dict.__getitem__(self, k))

    def subscribeToChanges(self):
        pass


def _dev(type_id, dev_id=1, enabled=True):
    d = MagicMock()
    d.deviceTypeId = type_id
    d.id = dev_id
    d.enabled = enabled
    d.name = "dev-" + type_id
    d.states = {}
    return d


def _states_written(dev):
    """{key: value} for every updateStatesOnServer call on a device stub."""
    out = {}
    for call in dev.updateStatesOnServer.call_args_list:
        for item in call[0][0]:
            out[item["key"]] = item["value"]
    return out


def _indigo_with(**attrs):
    """A stand-in for plugin.indigo with just the parts a test sets (patched onto the plugin
    module, so the result does not depend on which test file imported plugin first)."""
    m = MagicMock()
    for k, v in attrs.items():
        setattr(m, k, v)
    return patch.object(plugin, "indigo", m)


class _Base(unittest.TestCase):

    def setUp(self):
        self.dd = _tmpdirs.mkdtemp()
        stack = [patch.object(plugin.Plugin, "_get_data_dir", return_value=self.dd),
                 patch.object(plugin, "install_timestamp_filter", None),
                 patch.object(plugin.Plugin, "logger", MagicMock(), create=True),
                 patch.object(plugin, "log", MagicMock())]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        self.p = plugin.Plugin("com.example.test", "Test", "0.0", {})


class TestDeviceLifecycle(_Base):

    def test_device_start_comm_seeds_the_device(self):
        dev = _dev("batteryManager", 11)
        with _indigo_with(devices=_Devices({11: dev})):
            self.p.deviceStartComm(dev)
        dev.stateListOrDisplayStateIdChanged.assert_called_once()
        self.assertEqual(_states_written(dev).get("managerStatus"), "Initialising")

    def test_the_manager_device_is_seeded_with_happy_hour_tokens_not_reported(self):
        dev = _dev("batteryManager", 12)
        self.p._set_device_initial_state(dev)
        written = _states_written(dev)
        self.assertIn("happyHourTokens", written)
        self.assertEqual(written["happyHourTokens"], -1)   # 0 would claim "you have no tokens"

    def test_find_device_skips_a_disabled_device(self):
        off = _dev("batteryManager", 21, enabled=False)
        on = _dev("batteryManager", 22)
        with _indigo_with(devices=_Devices({21: off, 22: on})):
            self.assertIs(self.p._find_device("batteryManager"), on)
        with _indigo_with(devices=_Devices({21: off})):
            self.assertIsNone(self.p._find_device("batteryManager"))


class TestTriggers(_Base):

    @staticmethod
    def _trigger(tid, type_id):
        return types.SimpleNamespace(id=tid, pluginTypeId=type_id)

    def test_trigger_start_processing_stores_the_trigger(self):
        t = self._trigger(5, "importStarted")
        self.p.triggerStartProcessing(t)
        self.assertIs(self.p.event_triggers[5], t)
        self.p.triggerStopProcessing(t)
        self.assertNotIn(5, self.p.event_triggers)

    def test_trigger_event_fires_only_the_matching_triggers(self):
        fired = []
        for t in (self._trigger(1, "importStarted"), self._trigger(2, "exportStarted"),
                  self._trigger(3, "importStarted")):
            self.p.triggerStartProcessing(t)
        trigger = MagicMock()
        trigger.execute.side_effect = lambda t: fired.append(t.id)
        with _indigo_with(trigger=trigger):
            self.p._trigger_event("importStarted")
        self.assertEqual(sorted(fired), [1, 3])


class TestPauseVariable(_Base):

    def test_a_paused_variable_is_read_as_paused(self):
        for value, expected in ((" Paused ", True), ("true", True), ("1", True),
                                ("false", False), ("", False)):
            with self.subTest(value=value):
                with _indigo_with(variables=_Vars({"sigen_manager_paused": value})):
                    self.p.store["manager_paused"] = not expected
                    self.p._ensure_pause_variable()
                self.assertIs(self.p.store["manager_paused"], expected)

    def test_startup_creates_the_pause_variable(self):
        p = self.p
        for name in ("_init_modules", "_init_timeseries_db", "_refresh_forecast",
                     "_rehydrate_vpp_state", "_write_site_config", "_log_bank_first_setting",
                     "_log_tariff_override_setting", "_log_saving_session_auto_join_setting",
                     "_check_for_update", "_ensure_pause_variable"):
            setattr(p, name, MagicMock())
        p.forecast = None
        p.pluginVersion = "0.0"
        p.pluginPrefs = {}
        with patch.object(plugin, "_ensure_plugin_log", MagicMock()), \
                patch.object(plugin, "WebDashboard", MagicMock()), \
                _indigo_with(devices=_Devices(), variables=_Vars()):
            p.startup()
        p._ensure_pause_variable.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
