#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_manager_behaviour.py
# Description: Behaviour tests for decision-engine and pause plumbing that no test covered
#              before the split of plugin.py (Fable's stage 12 audit): the winter buffer
#              is applied from October to March only, variableUpdated and the Pause
#              action pause and resume the manager, and _set_flood_prev_target saves
#              through the atomic write.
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


import datetime as _dt
import json


def _indigo_with(**attrs):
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
                 patch.object(plugin, "log", MagicMock()),
                 patch.object(plugin.indigo.PluginBase, "variableUpdated", lambda self, a, b: None,
                              create=True)]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        self.p = plugin.Plugin("com.example.test", "Test", "0.0", {"winterBufferPct": "25"})
        self.p.pluginPrefs = {"winterBufferPct": "25"}   # the real PluginBase sets this


class TestTheWinterBuffer(_Base):

    def _floor_on(self, year, month, day, floor=15.0, prefs=None):
        if prefs is not None:
            self.p.pluginPrefs = prefs
        snap = types.SimpleNamespace(dawn_target_pct=floor)
        with patch.object(plugin, "_london_now", return_value=_dt.datetime(year, month, day, 12, 0)):
            self.p._apply_seasonal_override(snap)
        return snap.dawn_target_pct

    def test_the_floor_is_raised_from_october_to_march(self):
        for (m, d) in ((10, 1), (11, 15), (12, 31), (1, 1), (2, 14), (3, 31)):
            with self.subTest(month=m, day=d):
                self.assertEqual(self._floor_on(2026, m, d), 25.0)
        self.assertEqual(self.p.store["seasonal_override_applied"], 25.0)

    def test_the_floor_is_left_alone_from_april_to_september(self):
        for (m, d) in ((4, 1), (5, 20), (7, 1), (8, 31), (9, 30)):
            with self.subTest(month=m, day=d):
                self.assertEqual(self._floor_on(2026, m, d), 15.0)
        self.assertIsNone(self.p.store.get("seasonal_override_applied"))

    def test_a_buffer_below_the_floor_never_lowers_it(self):
        self.assertEqual(self._floor_on(2026, 12, 1, floor=30.0), 30.0)


class TestPauseAndResume(_Base):

    def setUp(self):
        super().setUp()
        p = self.p
        p._flux_preempt = MagicMock()
        p._flux_clear_preempt = MagicMock()
        p._disengage_to_safe_baseline = MagicMock()
        p._find_device = MagicMock(return_value=None)
        p._ensure_var = MagicMock(return_value=None)
        p._sigenergy_folder_id = MagicMock(return_value=1)

    @staticmethod
    def _var(value):
        return types.SimpleNamespace(name="sigen_manager_paused", value=value)

    def test_variable_updated_pauses_when_the_variable_reads_paused(self):
        for value in ("true", " Paused ", "1"):
            with self.subTest(value=value):
                self.p.store["manager_paused"] = False
                self.p._disengage_to_safe_baseline.reset_mock()
                self.p.variableUpdated(self._var("false"), self._var(value))
                self.assertIs(self.p.store["manager_paused"], True)
                self.p._disengage_to_safe_baseline.assert_called_once_with("Pause")

    def test_variable_updated_resumes_when_the_variable_clears(self):
        self.p.store["manager_paused"] = True
        self.p.store["last_manager"] = 123.0
        self.p.variableUpdated(self._var("true"), self._var("false"))
        self.assertIs(self.p.store["manager_paused"], False)
        self.assertEqual(self.p.store["last_manager"], 0.0)
        self.p._flux_clear_preempt.assert_called_once()

    def test_variable_updated_ignores_other_variables_and_unchanged_values(self):
        self.p.store["manager_paused"] = False
        other = types.SimpleNamespace(name="something_else", value="true")
        self.p.variableUpdated(other, other)
        self.assertIs(self.p.store["manager_paused"], False)
        self.p.variableUpdated(self._var("false"), self._var("false"))
        self.p._disengage_to_safe_baseline.assert_not_called()

    def test_the_pause_action_pauses_the_manager(self):
        self.p.store["manager_paused"] = False
        self.p.actionPauseManager(MagicMock())
        self.assertIs(self.p.store["manager_paused"], True)
        self.p._disengage_to_safe_baseline.assert_called_once_with("Pause")

    def test_the_resume_action_resumes_the_manager(self):
        self.p.store["manager_paused"] = True
        self.p.actionResumeManager(MagicMock())
        self.assertIs(self.p.store["manager_paused"], False)


class TestTheTickChecksTheLedger(_Base):
    """_tick runs _check_ledger_freshness on the first tick after a start, because
    last_ledger_check starts at 0.0, and then only once per interval."""

    STAGES = ("_poll_modbus", "_refresh_forecast", "_cold_warmup_tick", "_flux_supervisor_tick",
              "_vpp_watch_carried_window", "_stop_overnight_charge_at_cutoff", "_evaluate_manager",
              "_start_octopus_refresh", "_refresh_consumption_profile", "_settle_whole_house_costs",
              "_poll_vpp", "_save_accumulators", "_publish_house_cost", "_save_house_cost",
              "_check_midnight", "_check_scheduled_import", "_start_storm_watch",
              "_check_saving_sessions", "_check_free_hour_credits", "_log_halfhourly_to_db",
              "_write_energy_summary_variables", "_retry_vpp_handback", "_scan_axle_mail",
              "_poll_axle_account", "_check_happy_hour_overrun", "_check_ledger_freshness")

    def test_the_first_tick_after_a_start_checks_the_ledger_and_the_next_does_not(self):
        p = self.p
        for name in self.STAGES:
            setattr(p, name, MagicMock())
        p._vpp_poll_interval = MagicMock(return_value=60)
        p._saving_sessions_interval = MagicMock(return_value=3600)
        self.assertEqual(p.store["last_ledger_check"], 0.0)
        now = 1_800_000_000.0
        with patch.object(plugin, "_ensure_plugin_log", MagicMock()):
            p._tick(now)
            p._check_ledger_freshness.assert_called_once_with()
            self.assertEqual(p.store["last_ledger_check"], now)
            p._tick(now + 10)
        p._check_ledger_freshness.assert_called_once_with()


class TestTheCoverForecastUsesItsOwnTrackingFactor(_Base):
    """_flux_pv_forecast(cover=True) scales today's forecast by _cover_track_factor (no 0.6
    floor), not by the manager's own pv_track_factor."""

    def _today_bias(self, cover):
        p = self.p
        today = plugin._local_today_str()
        p.store.update({"pv_track_date": today, "pv_track_ratio": 0.1,
                        "pv_track_actual_kwh": 1.0, "pv_track_forecast_kwh": 10.0,
                        "pv_track_factor": 0.6})          # the manager's floored figure
        p.latest_forecast_data = {"_hourly_p50_today": {today + " 12:00:00": 1.0},
                                  "biasFactor": 1.0}
        seen = {}
        with patch.object(plugin._flux_strategy, "HourlyPvForecast",
                          side_effect=lambda buckets, tz, bias, bias_by_date: seen.update(
                              by_date=bias_by_date)):
            p._flux_pv_forecast(cover=cover)
        return seen["by_date"][plugin._london_today()]

    def test_the_cover_path_applies_the_cover_factor_and_the_planner_path_the_managers(self):
        self.p.store.update({"pv_track_date": plugin._local_today_str(), "pv_track_ratio": 0.1,
                             "pv_track_actual_kwh": 1.0, "pv_track_forecast_kwh": 10.0})
        cover_factor = self.p._cover_track_factor()
        self.assertLess(cover_factor, 0.6)                 # no floor: well under the manager's
        self.assertAlmostEqual(self._today_bias(cover=True), cover_factor)
        self.assertAlmostEqual(self._today_bias(cover=False), 0.6)


class TestFloodTargetIsSavedCrashSafe(_Base):

    def _saved(self):
        with open(os.path.join(self.dd, "accumulators.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_set_writes_the_target_through_the_atomic_write(self):
        path = os.path.join(self.dd, "accumulators.json")
        with patch.object(os, "replace", wraps=os.replace) as replace:
            self.p._set_flood_prev_target(55.0)
        replace.assert_any_call(path + ".tmp", path)      # temp file, then swapped in
        self.assertFalse(os.path.exists(path + ".tmp"))
        self.assertEqual(self._saved()["flood_prev_target_soc"], 55.0)
        self.assertEqual(self.p.pluginPrefs["floodPrevTargetSoc"], "55.0")
        self.assertEqual(self.p.store["flood_prev_target_soc"], 55.0)

    def test_clear_writes_zero_through_the_atomic_write(self):
        self.p._set_flood_prev_target(55.0)
        with patch.object(os, "replace", wraps=os.replace) as replace:
            self.p._set_flood_prev_target(None)
        replace.assert_any_call(os.path.join(self.dd, "accumulators.json") + ".tmp",
                                os.path.join(self.dd, "accumulators.json"))
        self.assertEqual(self._saved()["flood_prev_target_soc"], 0)
        self.assertEqual(self.p.pluginPrefs["floodPrevTargetSoc"], "")
        self.assertIsNone(self.p.store["flood_prev_target_soc"])


if __name__ == "__main__":
    unittest.main()
