#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_review_2026_12_06_config.py
# Description: Pins the last batch of the 06-12-2026 deep review: settings, the
#              device and variable writers, the small accounting faults, the
#              dashboard server, the tidy-ups and the diagnostics (findings 15 to
#              21, 23, 34, 70, 82, 83, 85, 86, 89, 91, 105 to 109, 117 to 119,
#              128 to 135, 138 to 140, 142 and 143), the half-hourly gap on the
#              two clock-change nights, the export limit read while export is
#              off, and the rule that no text the plugin says holds a character
#              outside ASCII.
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.0

import contextlib
import dataclasses
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
import types
import tokenize
import unittest
import urllib.error
import xml.etree.ElementTree as ET
import zoneinfo
from collections import defaultdict
from datetime import datetime, time as dtime, timedelta, timezone
from unittest.mock import MagicMock, patch

import _tmpdirs

BUNDLE = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..",
    "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin"))
sys.path.insert(0, BUNDLE)

import test_plugin_daily_energy as DE      # noqa: E402  (the repo's own plugin factory)
import test_device_lifecycle as DL         # noqa: E402  (its indigo stand-ins)
import test_review_2026_12_06_tick as TK   # noqa: E402  (the real-plugin and half-hourly harness)
import test_battery_manager as BMT         # noqa: E402  (its snapshot factory)
import test_concurrency as TC              # noqa: E402  (a plugin that can build the status)
import test_web_dashboard as WD            # noqa: E402  (header and plugin stand-ins)
import test_flux_supervisor as FS          # noqa: E402  (its Flux day and inverter stand-in)
import test_day_shape as DS                # noqa: E402  (its day rows and plugin)
import test_octopus_api as OAT             # noqa: E402  (its account stand-in)
import plugin                              # noqa: E402
import battery_manager as bm               # noqa: E402
import daily_energy                        # noqa: E402
import economics                           # noqa: E402
import flux_execution                      # noqa: E402
import flux_strategy                       # noqa: E402
import octopus_api                         # noqa: E402
import openmeteo_forecast                  # noqa: E402
import storm_watch                         # noqa: E402
import tick_stages                         # noqa: E402
import web_dashboard                       # noqa: E402
from london_time import london_tz          # noqa: E402

SUITE  = os.path.dirname(os.path.abspath(__file__))
MASTER = "/Library/Application Support/Perceptive Automation"


def _lines(mock, level=None):
    """The text of each call to a patched plugin.log (optionally of one level)."""
    return [str(c.args[0]) for c in mock.call_args_list
            if level is None or c.kwargs.get("level") == level]


def _is_plain(case, line):
    """A log line a person can read: ASCII, a sentence, no key=value dump."""
    case.assertTrue(line.isascii(), line)
    case.assertTrue(line.rstrip().endswith("."), line)
    case.assertNotIn("=", line)
    case.assertNotIn("|", line)


class _ClockAt:
    """Pin plugin.datetime and plugin.time to one moment.

    `when` is an aware datetime. `host` is the zone the HOST is set to: a bare
    datetime.now() answers in it, as it does on a real machine, and
    datetime.now(tz) answers in the zone asked for. Defaults to London.
    """

    def __init__(self, when, host=None):
        self.when = when
        self.host = host or london_tz()

    def __enter__(self):
        when, host = self.when, self.host
        self.real_dt, self.real_time = plugin.datetime, plugin.time

        class _Clock(self.real_dt):
            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return when.astimezone(host).replace(tzinfo=None)
                return when.astimezone(tz)

        real_time = self.real_time

        class _Time:
            def __getattr__(self, name):
                return getattr(real_time, name)

            @staticmethod
            def time():
                return when.timestamp()

        plugin.datetime, plugin.time = _Clock, _Time()
        return self

    def __exit__(self, *exc):
        plugin.datetime, plugin.time = self.real_dt, self.real_time
        return False


def _london(y, mo, d, h, mi, fold=0):
    """An aware London datetime (fold=1 for the second pass of the repeated hour)."""
    return datetime(y, mo, d, h, mi, tzinfo=london_tz(), fold=fold)


# ================================================================
# Finding 15 - the bundle's own modules win over the shared folder
# ================================================================

class TestTheBundleWinsOverTheSharedFolder(unittest.TestCase):

    def test_the_shared_folder_comes_after_the_bundle_on_the_path(self):
        code = (
            "import os, sys, json\n"
            f"sys.path.insert(0, {SUITE!r})\n"
            f"os.chdir({BUNDLE!r})\n"
            "import test_device_lifecycle  # the indigo stand-in, then plugin itself\n"
            "import plugin, plugin_utils\n"
            f"print(json.dumps([sys.path.index({BUNDLE!r}), sys.path.index({MASTER!r}),"
            " os.path.dirname(os.path.abspath(plugin_utils.__file__))]))\n")
        env = dict(os.environ, HOME=_tmpdirs.mkdtemp())
        out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                             encoding="utf-8", errors="replace", env=env, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        bundle_at, master_at, utils_dir = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertLess(bundle_at, master_at)
        self.assertEqual(os.path.realpath(utils_dir), os.path.realpath(BUNDLE))


# ================================================================
# Findings 16 and 106 - the dawn target, and a dialog that saves
# ================================================================

class TestTheDawnTargetIsANumberThePlannerCanUse(unittest.TestCase):

    @staticmethod
    def _read(value):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.pluginPrefs = {"dawnSocTarget": value}
        return p._dawn_target_pct()

    def test_a_saved_value_that_is_not_a_real_number_reads_as_the_minimum(self):
        for bad in ("nan", "NaN", "inf", "-inf"):
            with self.subTest(saved=bad):
                self.assertEqual(self._read(bad), 15.0)

    def test_a_saved_value_out_of_range_is_held_inside_it(self):
        self.assertEqual(self._read("150"), 100.0)
        self.assertEqual(self._read("5"), 15.0)

    def test_a_good_value_is_read_as_it_is(self):
        self.assertEqual(self._read("22"), 22.0)
        self.assertEqual(self._read("100"), 100.0)


class TestTheDialogSavesWithoutTheFluxModules(TK._RealPlugin):
    """The Flux import is guarded so a broken half cannot stop the plugin. The
    Sunday-routine check then called it anyway, so no save could succeed."""

    VALUES = {"dawnSocTarget": "20", "sundayLaundryHours": "09:00-12:00",
              "sundayLaundryKwh": "3"}

    def test_the_dialog_still_saves(self):
        with patch.object(plugin, "_flux_strategy", None):
            result = self.p.validatePrefsConfigUi(dict(self.VALUES))
        self.assertIs(result[0], True)

    def test_the_planner_gets_no_habits_and_does_not_raise(self):
        self.p.pluginPrefs = dict(self.VALUES)
        with patch.object(plugin, "_flux_strategy", None):
            self.assertEqual(self.p._weekly_routine(), ())

    def test_with_the_modules_a_bad_routine_is_still_refused(self):
        hours_key = plugin.WEEKLY_ROUTINE_PREFS[0][1]
        kwh_key   = plugin.WEEKLY_ROUTINE_PREFS[0][2]
        result = self.p.validatePrefsConfigUi({hours_key: "nine to twelve", kwh_key: "3"})
        self.assertIs(result[0], False)
        self.assertIn(hours_key, result[2])


# ================================================================
# Findings 17 and 24 - the update check never holds the start back
# ================================================================

class _Reply:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


class TestTheUpdateCheckNeverHoldsTheStartBack(TK._RealPlugin):

    def _check(self, answer):
        """Run the check with GitHub answering `answer` (a payload or an exception).
        Returns the threads the request was made on."""
        made_on = []

        def urlopen(_req, timeout=None):
            made_on.append(threading.current_thread())
            if isinstance(answer, Exception):
                raise answer
            return _Reply(answer)

        self.p.pluginVersion = "5.150.23"
        with patch("urllib.request.urlopen", urlopen):
            worker = self.p._check_for_update()
            if worker is not None:
                worker.join(10)
                self.assertFalse(worker.is_alive())
        return made_on

    def test_the_request_is_made_on_a_thread_of_its_own(self):
        made_on = self._check(urllib.error.URLError("no route"))
        self.assertEqual(len(made_on), 1)
        self.assertIsNot(made_on[0], threading.current_thread())
        self.assertTrue(made_on[0].daemon)

    def test_a_check_that_fails_is_not_made_again_on_the_next_restart(self):
        self._check(urllib.error.URLError("no route"))
        self.assertTrue(self.p.pluginPrefs.get("lastUpdateCheck"))
        self.assertEqual(self._check(urllib.error.URLError("no route")), [])

    def test_a_day_later_it_is_made_again(self):
        self.p.pluginPrefs["lastUpdateCheck"] = (
            datetime.now() - timedelta(hours=25)).isoformat()
        self.assertEqual(len(self._check(urllib.error.URLError("no route"))), 1)

    def test_a_newer_release_is_still_announced(self):
        self._check({"tag_name": "v99.0.0", "html_url": "https://example.invalid/r"})
        said = [line for line in _lines(plugin.log) if "[Update]" in line]
        self.assertEqual(len(said), 1)
        self.assertIn("v99.0.0", said[0])
        self.assertIn("5.150.23", said[0])

    def test_the_same_release_says_nothing_in_the_event_log(self):
        self._check({"tag_name": "v5.150.23"})
        self.assertEqual([line for line in _lines(plugin.log) if "[Update]" in line], [])

    def test_an_answer_that_is_not_what_was_asked_for_does_not_raise(self):
        for odd in (["a", "list"], {"tag_name": None}, {"tag_name": "nightly"}):
            with self.subTest(answer=odd):
                self.p.pluginPrefs.pop("lastUpdateCheck", None)
                self._check(odd)


# ================================================================
# Findings 18 and 23 - a restart does not write placeholders over real states
# ================================================================

class TestARestartKeepsWhatTheDevicesKnow(DL._Base):

    def test_the_axle_monitor_shows_the_window_in_progress(self):
        p = self.p
        p.pluginPrefs = {}
        p.store.update({"vpp_state": "active", "vpp_active": True,
                        "vpp_last_export_kwh": 3.21})
        p._vpp_ledger_summary = MagicMock(return_value={})
        dev = DL._dev("axleVppMonitor", 31)
        with patch.object(plugin, "vpp_log", MagicMock()):
            p._set_device_initial_state(dev)
        written = DL._states_written(dev)
        self.assertEqual(written.get("vppState"), "active")
        self.assertEqual(written.get("vppStatus"), "Active")
        self.assertEqual(written.get("vppLastExportKwh"), "3.21")

    def test_the_axle_monitor_with_nothing_on_reads_idle(self):
        p = self.p
        p.pluginPrefs = {}
        p._vpp_ledger_summary = MagicMock(return_value={})
        dev = DL._dev("axleVppMonitor", 32)
        with patch.object(plugin, "vpp_log", MagicMock()):
            p._set_device_initial_state(dev)
        written = DL._states_written(dev)
        self.assertEqual(written.get("vppState"), plugin.VPP_IDLE)
        self.assertEqual(written.get("vppStatus"), "Standby")

    def test_the_last_action_is_not_written_over(self):
        dev = DL._dev("batteryManager", 33)
        dev.states = {"currentAction": "Night Export Active"}
        self.p._set_device_initial_state(dev)
        self.assertNotIn("currentAction", DL._states_written(dev))

    def test_a_new_manager_device_starts_in_the_words_the_plugin_uses(self):
        dev = DL._dev("batteryManager", 34)
        self.p._set_device_initial_state(dev)
        self.assertEqual(DL._states_written(dev).get("currentAction"), "Self Consumption")


class TestStartupLeavesTheDevicesToDeviceStartComm(TK._RealPlugin):

    def test_startup_writes_no_device_state(self):
        p = self.p
        for name in TK.STARTUP_STEPS:
            setattr(p, name, MagicMock(name=name))
        p.forecast, p.pluginVersion, p.pluginPrefs = None, "0.0", {}
        p._set_device_initial_state = MagicMock()
        devs = DL._Devices({1: DL._dev("batteryManager", 1), 2: DL._dev("axleVppMonitor", 2)})
        with patch.object(plugin, "WebDashboard", MagicMock()), \
                DL._indigo_with(devices=devs, variables=DL._Vars()):
            p.startup()
            p._set_device_initial_state.assert_not_called()
            for dev in devs.values():
                dev.updateStatesOnServer.assert_not_called()
            # ... and Indigo's call for each device is what seeds it.
            p.deviceStartComm(devs[1])
        p._set_device_initial_state.assert_called_once()


# ================================================================
# Finding 19 - a variable that was deleted is found or made again
# ================================================================

class _VariableServer:
    """indigo.variables and indigo.variable, enough of them: by name or id,
    create, updateValue, and a KeyError for anything that is not there."""

    def __init__(self):
        self.by_id   = {}
        self.next_id = 100
        self.refuse  = set()        # names whose update always raises

    # indigo.variables[...]
    def __getitem__(self, key):
        for var in self.by_id.values():
            if key in (var.id, var.name):
                return var
        raise KeyError(key)

    def create(self, name, value="", folder=0):
        var = types.SimpleNamespace(id=self.next_id, name=name, value=value)
        self.next_id += 1
        self.by_id[var.id] = var
        return var

    def updateValue(self, var_id, value):
        var = self.by_id.get(var_id)
        if var is None:
            raise KeyError(f"no variable {var_id}")
        if var.name in self.refuse:
            raise RuntimeError(f"{var.name} cannot be written")
        var.value = value

    def delete(self, name):
        self.by_id = {i: v for i, v in self.by_id.items() if v.name != name}

    def value(self, name):
        return self[name].value

    def patch(self):
        return DL._indigo_with(variables=self, variable=self)


class TestADeletedVariableIsWrittenAgain(DL._Base):

    def setUp(self):
        super().setUp()
        self.server = _VariableServer()

    def test_a_variable_deleted_in_the_client_is_made_again(self):
        with self.server.patch():
            self.assertTrue(plugin._write_var(self.p, "sigen_test_var", 1, "one"))
            self.server.delete("sigen_test_var")
            self.assertTrue(plugin._write_var(self.p, "sigen_test_var", 1, "two"))
            self.assertEqual(self.server.value("sigen_test_var"), "two")

    def test_one_deleted_and_made_again_by_hand_is_found_under_its_name(self):
        with self.server.patch():
            plugin._write_var(self.p, "sigen_test_var", 1, "one")
            self.server.delete("sigen_test_var")
            mine = self.server.create("sigen_test_var", "by hand")
            plugin._write_var(self.p, "sigen_test_var", 1, "two")
            self.assertEqual(mine.value, "two")
            self.assertEqual(len(self.server.by_id), 1)

    def test_the_pause_variable_is_written_again_after_it_was_deleted(self):
        p = self.p
        p._sigenergy_folder_id = lambda: 1
        p._flux_preempt = MagicMock()
        p._disengage_to_safe_baseline = MagicMock()
        p._find_device = lambda _type: None
        p.modbus = None
        with self.server.patch():
            plugin._write_var(p, "sigen_manager_paused", 1, "false")
            self.server.delete("sigen_manager_paused")
            p._set_manager_paused(True, "a test")
            self.assertEqual(self.server.value("sigen_manager_paused"), "true")

    def test_a_variable_that_cannot_be_written_twice_is_raised_to_the_caller(self):
        self.server.refuse.add("sigen_test_var")
        with self.server.patch():
            with self.assertRaises(RuntimeError):
                plugin._write_var(self.p, "sigen_test_var", 1, "one")

    def test_an_unchanged_value_is_not_written_again(self):
        with self.server.patch():
            plugin._write_var(self.p, "sigen_test_var", 1, "one")
            self.server.refuse.add("sigen_test_var")      # a write now would raise
            self.assertTrue(plugin._write_var(self.p, "sigen_test_var", 1, "one",
                                              only_if_changed=True))


class TestOneTariffVariableCannotStopTheRest(unittest.TestCase):
    """The tariff variables were written under one try, so the first that
    failed left every one after it in the list stale."""

    def _run(self, refuse):
        written = {}

        def update(name, value):
            if name in refuse:
                raise RuntimeError("the server said no")
            written[name] = value

        fake = types.SimpleNamespace(
            octopus=types.SimpleNamespace(get_active_rate_schedule=lambda: {
                "product_code": "FLUX-IMPORT-23-02-14",
                "today_slots": [{"valid_from": "2026-10-17T18:00:00Z",
                                 "valid_to": "2026-10-18T01:00:00Z",
                                 "value_inc_vat": 23.1946}],
                "tomorrow_slots": []}),
            _sigenergy_folder_id=lambda: 1,
            _ensure_var=lambda name, folder: name,
            _export_tariff_is_banded=lambda: False,
            logger=MagicMock(), store={})
        fake_indigo = MagicMock()
        fake_indigo.variable.updateValue.side_effect = update
        log = MagicMock()
        with patch.object(plugin, "indigo", fake_indigo), patch.object(plugin, "log", log):
            plugin.Plugin._write_tariff_schedule_variables(
                fake, {"tariff_key": "flux", "display_name": "Flux"}, {})
        return written, log

    def test_the_variables_after_a_failed_one_are_still_written(self):
        everything, _ = self._run(refuse=())
        self.assertGreater(len(everything), 3)
        first = next(iter(everything))
        written, log = self._run(refuse={first})
        self.assertEqual(set(written), set(everything) - {first})
        warnings = _lines(log, "WARNING")
        self.assertEqual(len(warnings), 1)
        self.assertIn(first, warnings[0])
        self.assertTrue(warnings[0].isascii())

    def test_a_clean_pass_says_nothing(self):
        _, log = self._run(refuse=())
        self.assertEqual(_lines(log, "WARNING"), [])


# ================================================================
# Findings 20 and 105 - the manager device's two day figures
# ================================================================

def _manager_states(**store):
    p = MagicMock()
    p.store = defaultdict(lambda: None, vpp_active=False, import_active=False,
                          export_active=False, import_scheduled_time=None)
    p.store.update(store)
    p.pluginPrefs = {}
    p._dawn_states.return_value = ("", "")
    dev = MagicMock()
    dev.states = {}
    p._find_device.return_value = dev
    snap = MagicMock()
    snap.now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    plugin.Plugin._update_manager_device(p, bm.Decision(), snap)
    states = dev.updateStatesOnServer.call_args_list[0].args[0]
    return {s["key"]: s["value"] for s in states}


class TestTheManagerDevicesDayFigures(unittest.TestCase):

    def test_no_solar_against_a_forecast_reads_nought_not_a_hundred(self):
        self.assertEqual(_manager_states(pv_track_ratio=0.0)["pvTrackingPct"], 0)

    def test_too_early_to_judge_still_reads_a_hundred(self):
        self.assertEqual(_manager_states(pv_track_ratio=None)["pvTrackingPct"], 100)

    def test_a_ratio_is_shown_as_its_percent(self):
        self.assertEqual(_manager_states(pv_track_ratio=0.87)["pvTrackingPct"], 87)

    def test_a_need_that_is_not_known_yet_is_not_written_as_nought(self):
        self.assertNotIn("needTodayKwh", _manager_states(need_today_kwh=None))

    def test_a_known_need_is_written(self):
        self.assertEqual(_manager_states(need_today_kwh=18.44)["needTodayKwh"], 18.4)
        self.assertEqual(_manager_states(need_today_kwh=0.0)["needTodayKwh"], 0.0)


# ================================================================
# Finding 21 - a trigger switched on or off while an event fires
# ================================================================

class TestATriggerChangedWhileAnEventFires(DL._Base):

    def test_the_event_still_fires_every_trigger_it_started_with(self):
        p = self.p
        for tid in (1, 2, 3):
            p.triggerStartProcessing(types.SimpleNamespace(id=tid, pluginTypeId="importStarted"))
        fired = []

        def execute(trigger):
            fired.append(trigger.id)
            # Indigo's own thread switches one off and another on mid-event.
            p.event_triggers.pop(3, None)
            p.event_triggers[9] = types.SimpleNamespace(id=9, pluginTypeId="other")

        trigger = MagicMock()
        trigger.execute.side_effect = execute
        with DL._indigo_with(trigger=trigger):
            p._trigger_event("importStarted")
        self.assertEqual(fired, [1, 2, 3])


# ================================================================
# Finding 70 - the battery health history is never written over unread
# ================================================================

class TestTheBatteryHealthHistoryIsKept(unittest.TestCase):

    def setUp(self):
        self.dd = _tmpdirs.mkdtemp()
        self.path = os.path.join(self.dd, "soh_history.json")
        self.p = plugin.Plugin.__new__(plugin.Plugin)
        self.p.logger = MagicMock()
        self.p.data_dir = self.dd
        self.p.latest_inverter_data = {"batterySoh": 99.2}
        patcher = patch.object(plugin, "log", MagicMock())
        self.log = patcher.start()
        self.addCleanup(patcher.stop)

    def _write(self, text):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def _read(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def _aside(self):
        return [n for n in os.listdir(self.dd) if n.startswith("soh_history.json.unreadable-")]

    def test_a_reading_is_added_to_the_ones_already_there(self):
        self._write(json.dumps([{"date": "2026-11-23", "soh": 99.4}]))
        self.p._record_battery_soh_snapshot("2026-11-30")
        self.assertEqual(self._read(), [{"date": "2026-11-23", "soh": 99.4},
                                        {"date": "2026-11-30", "soh": 99.2}])
        self.assertEqual(self._aside(), [])

    def test_a_damaged_file_is_moved_aside_whole_not_written_over(self):
        damaged = '[{"date": "2026-11-23", "soh": 99.4}, {"date": "2026-1'
        self._write(damaged)
        self.p._record_battery_soh_snapshot("2026-11-30")
        aside = self._aside()
        self.assertEqual(len(aside), 1)
        with open(os.path.join(self.dd, aside[0]), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), damaged)
        self.assertEqual(self._read(), [{"date": "2026-11-30", "soh": 99.2}])
        errors = _lines(self.log, "ERROR")
        self.assertEqual(len(errors), 1)
        self.assertIn(aside[0], errors[0])

    def test_a_file_that_is_not_a_list_is_moved_aside_and_nothing_raises(self):
        self._write(json.dumps({"date": "2026-11-23", "soh": 99.4}))
        self.p._record_battery_soh_snapshot("2026-11-30")
        self.assertEqual(len(self._aside()), 1)
        self.assertEqual(self._read(), [{"date": "2026-11-30", "soh": 99.2}])

    def test_a_write_that_fails_part_way_leaves_the_old_file_whole(self):
        before = [{"date": "2026-11-23", "soh": 99.4}]
        self._write(json.dumps(before))
        with patch.object(plugin.os, "replace", side_effect=OSError("disk full")):
            self.p._record_battery_soh_snapshot("2026-11-30")
        self.assertEqual(self._read(), before)

    def test_an_entry_that_is_not_a_reading_does_not_stop_the_check(self):
        rows = [{"date": f"w{i}", "soh": 99.9} for i in range(60)]
        rows[-4] = "not an entry"          # the one the four-week check looks at
        rows[-52] = {"date": "w", "soh": "high"}
        self._write(json.dumps(rows))
        self.p._record_battery_soh_snapshot("2026-11-30")
        self.assertEqual(len(self._read()), 61)

    def test_no_reading_writes_nothing(self):
        for missing in ({}, {"batterySoh": None}, {"batterySoh": 0}, {"batterySoh": "n/a"}):
            with self.subTest(data=missing):
                self.p.latest_inverter_data = missing
                self.p._record_battery_soh_snapshot("2026-11-30")
                self.assertFalse(os.path.exists(self.path))


# ================================================================
# Finding 117 and the three-hour gap - the half-hourly record's clock
# ================================================================

def _iso(dt):
    return dt.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")


class TestTheHalfHourlyRecordKeepsLondonTime(TK._HH):

    def test_a_row_is_labelled_in_london_time_whatever_the_host_is_set_to(self):
        from zoneinfo import ZoneInfo
        anchor = _london(2026, 7, 1, 16, 30)
        now    = _london(2026, 7, 1, 17, 0)
        p = TK._hh_plugin(self.tmp, _iso(anchor))
        with _ClockAt(now, host=ZoneInfo("UTC")):
            p._log_halfhourly_to_db_impl()
        rows = TK._hh_rows(self.tmp)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["slot_start"], "2026-07-01T16:30:00")
        self.assertEqual(rows[0]["slot_end"], "2026-07-01T17:00:00")   # not 16:00, the host's

    def test_the_peak_solar_time_is_london_time(self):
        from zoneinfo import ZoneInfo
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"peak_soc": 0.0, "min_soc": 100.0, "peak_pv_w": 0, "peak_pv_time": ""}
        with _ClockAt(_london(2026, 7, 1, 13, 5), host=ZoneInfo("Pacific/Auckland")):
            p._track_energy_extremes({"batterySoc": 50.0, "pvPowerWatts": 9000})
            p._track_energy_extremes({"batterySoc": 50.0, "pvPowerWatts": 9000})
        self.assertEqual(p.store["peak_pv_time"], "13:05")


class TestTheGapIsRealTimeOnTheClockChangeNights(TK._HH):
    """The gap since the last row was the difference of two local labels, so it
    was an hour long on the night the clocks go forward and an hour short on
    the night they go back."""

    def _row_after(self, anchor, elapsed):
        now = (anchor.astimezone(timezone.utc) + elapsed).astimezone(london_tz())
        p = TK._hh_plugin(self.tmp, _iso(anchor))
        p.store["hh_anchor_epoch"] = anchor.timestamp()
        with _ClockAt(now):
            p._log_halfhourly_to_db_impl()
        return p, now, TK._hh_rows(self.tmp)

    def test_clocks_forward_two_hours_five_minutes_is_still_a_row(self):
        # 28 March 2027: 01:00 GMT becomes 02:00 BST. 00:55 to 04:00 on the
        # clock is 2 hours 5 minutes of real time.
        anchor = _london(2027, 3, 28, 0, 55)
        p, now, rows = self._row_after(anchor, timedelta(hours=2, minutes=5))
        self.assertEqual((now.hour, now.minute), (4, 0))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["slot_start"], "2027-03-28T00:55:00")
        self.assertAlmostEqual(rows[0]["home_kwh"], 0.9)
        self.assertEqual(TK._warnings(self.log), [])

    def test_clocks_back_three_and_a_half_hours_is_not_one_row(self):
        # 31 October 2027: 02:00 BST becomes 01:00 GMT. 00:55 to 03:25 on the
        # clock is 3 hours 30 minutes of real time.
        anchor = _london(2027, 10, 31, 0, 55)
        p, now, rows = self._row_after(anchor, timedelta(hours=3, minutes=30))
        self.assertEqual((now.hour, now.minute), (3, 25))
        self.assertEqual(rows, [])
        warnings = TK._warnings(self.log)
        self.assertEqual(len(warnings), 1)
        self.assertIn("3 hours 30 minutes", warnings[0])

    def test_an_ordinary_night_is_unchanged(self):
        anchor = _london(2027, 1, 12, 0, 55)
        _, _, rows = self._row_after(anchor, timedelta(minutes=30))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["slot_end"], "2027-01-12T01:25:00")

    def test_the_moment_of_each_anchor_is_kept_and_saved(self):
        anchor = _london(2027, 1, 12, 0, 55)
        p, now, _ = self._row_after(anchor, timedelta(minutes=30))
        self.assertEqual(p.store["hh_anchor_epoch"], now.timestamp())

    def test_an_anchor_saved_before_this_change_still_works_by_its_label(self):
        anchor = _london(2027, 1, 12, 0, 55)
        p = TK._hh_plugin(self.tmp, _iso(anchor))          # no moment kept with it
        with _ClockAt(anchor + timedelta(minutes=30)):
            p._log_halfhourly_to_db_impl()
        self.assertEqual(len(TK._hh_rows(self.tmp)), 1)

    # ---- batch H, point 10: the labels of the row that spans the change ----

    @staticmethod
    def _label(text):
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S")

    def test_clocks_back_the_row_across_the_change_is_not_labelled_backwards(self):
        # 31 October 2027: 01:45 BST, and half an hour later it is 01:15 GMT.
        # The row was labelled 01:45 to 01:15: it ended before it began.
        anchor = _london(2027, 10, 31, 1, 45)
        p, now, rows = self._row_after(anchor, timedelta(minutes=30))
        self.assertEqual((now.hour, now.minute, now.fold), (1, 15, 1))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["slot_end"], "2027-10-31T01:15:00")
        self.assertEqual(rows[0]["slot_start"], "2027-10-31T00:45:00",
                         "the row must begin before it ends, half an hour before")
        self.assertAlmostEqual(rows[0]["home_kwh"], 0.9)             # nothing lost
        self.assertEqual(p.store["hh_anchor_at"], "2027-10-31T01:15:00")
        self.assertEqual(TK._warnings(self.log), [])

    def _a_night_of_rows(self, first, count, step=timedelta(minutes=30)):
        """Write `count` rows one `step` apart, the first one ending a step
        after `first`. Each has 0.9 kWh of house use."""
        p = TK._hh_plugin(self.tmp, _iso(first))
        p.store["hh_anchor_epoch"] = first.timestamp()
        for i in range(1, count + 1):
            now  = (first.astimezone(timezone.utc) + step * i).astimezone(london_tz())
            snap = dict(TK.HH_SNAP0)
            snap["home"] = TK.HH_SNAP0["home"] + 0.9 * i
            p.daily_energy.lifetime_snapshot.return_value = snap
            with _ClockAt(now):
                p._log_halfhourly_to_db_impl()
        return TK._hh_rows(self.tmp)

    def test_clocks_back_every_row_of_the_night_begins_before_it_ends(self):
        # As in life the rows are a few seconds over the half hour apart, so no
        # two have the same start and none merge.
        step = timedelta(minutes=30, seconds=7)
        rows = self._a_night_of_rows(_london(2027, 10, 30, 23, 35), 10, step)   # to 03:36 GMT
        self.assertEqual(len(rows), 10)
        for row in rows:
            start, end = self._label(row["slot_start"]), self._label(row["slot_end"])
            self.assertLess(start, end, f"{row['slot_start']} to {row['slot_end']}")
            self.assertEqual(end - start, step)
            self.assertAlmostEqual(row["home_kwh"], 0.9)
        self.assertAlmostEqual(sum(r["home_kwh"] for r in rows), 9.0)
        self.assertEqual(rows[-1]["slot_end"], "2027-10-31T03:36:10")

    def test_clocks_back_two_passes_with_the_same_start_still_keep_every_kwh(self):
        # Written on the quarter hours, the row across the change is labelled
        # 00:45 to 01:15, the same as the row before the change. They merge, as
        # the two passes of the repeated hour always have, and nothing is lost.
        rows = self._a_night_of_rows(_london(2027, 10, 31, 0, 15), 6)     # to 02:15 GMT
        self.assertEqual(len(rows), 4)                               # two pairs merged
        for row in rows:
            self.assertLess(self._label(row["slot_start"]), self._label(row["slot_end"]))
        self.assertAlmostEqual(sum(r["home_kwh"] for r in rows), 5.4)

    def test_clocks_forward_the_row_across_the_change_reads_back_as_half_an_hour(self):
        # 28 March 2027: 00:45 GMT, and half an hour later it is 02:15 BST. The
        # two labels are an hour and a half apart on the clock, and that is right:
        # read back as London times they are the half hour that really passed.
        anchor = _london(2027, 3, 28, 0, 45)
        p, now, rows = self._row_after(anchor, timedelta(minutes=30))
        self.assertEqual((now.hour, now.minute), (2, 15))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["slot_start"], "2027-03-28T00:45:00")
        self.assertEqual(rows[0]["slot_end"], "2027-03-28T02:15:00")
        start = self._label(rows[0]["slot_start"]).replace(tzinfo=london_tz())
        end   = self._label(rows[0]["slot_end"]).replace(tzinfo=london_tz())
        self.assertEqual(end.astimezone(timezone.utc) - start.astimezone(timezone.utc),
                         timedelta(minutes=30))

    def test_clocks_forward_every_row_of_the_night_begins_before_it_ends(self):
        rows = self._a_night_of_rows(_london(2027, 3, 27, 23, 35), 8)     # to 04:35 BST
        self.assertEqual(len(rows), 8)
        for row in rows:
            self.assertLess(self._label(row["slot_start"]), self._label(row["slot_end"]))
        self.assertAlmostEqual(sum(r["home_kwh"] for r in rows), 7.2)


class TestTheAnchorsMomentSurvivesARestart(TK._RealPlugin):

    def test_it_is_saved_and_comes_back(self):
        p = self.p
        p.data_dir = self.dd
        p.store.update({"hh_anchor_lifetime": dict(TK.HH_SNAP0), "hh_anchor_soc_pct": 61.5,
                        "hh_anchor_at": TK._ago(minutes=12), "hh_anchor_epoch": 1_800_000_123.5})
        p._save_accumulators()
        p.store["hh_anchor_epoch"] = None
        p._load_accumulators()
        self.assertEqual(p.store["hh_anchor_epoch"], 1_800_000_123.5)


# ================================================================
# Finding 118 - yesterday's total is not shown under today's name
# ================================================================

class TestAKeyWithNoFigureYetAfterMidnight(DE._Tmp):
    """A restart or an outage across midnight can leave a counter with no
    anchor for the new day until it is next read."""

    def _over_midnight_without_the_charge_counter(self):
        p = DE._mk(self.tmp)
        drop = ("batteryChargeLifetimeKwh",)
        with patch.object(plugin, "_local_today_str", return_value=DE.D1):
            p._observe_energy_counters(DE._data(read_at=DE.MID_D1 + 20, drop=drop))
            p._observe_energy_counters(DE._data(pv=7630.0, home=4020.0, exp=3600.0, dis=2394.0,
                                                read_at=DE.MID_D2 - 30, drop=drop,
                                                daily_chg=6.5))
        self.assertEqual(p.store["battery_charge_daily_kwh"], 6.5)     # yesterday's
        with patch.object(plugin, "_local_today_str", return_value=DE.D2):
            with patch("plugin.time.time", return_value=DE.MID_D2 + 700):
                p._check_midnight_impl()
        return p, drop

    def test_the_new_day_does_not_start_with_yesterdays_total(self):
        p, _ = self._over_midnight_without_the_charge_counter()
        self.assertEqual(p.store["today_date"], DE.D2)
        self.assertEqual(p.store["battery_charge_daily_kwh"], 0.0)
        self.assertTrue(p.store["energy_day_partial"])

    def test_the_day_stops_being_partial_once_the_key_is_read(self):
        p, drop = self._over_midnight_without_the_charge_counter()
        with patch.object(plugin, "_local_today_str", return_value=DE.D2):
            p._observe_energy_counters(DE._data(pv=7630.5, home=4020.4, exp=3600.0, dis=2394.2,
                                                read_at=DE.MID_D2 + 900, drop=drop,
                                                daily_chg=0.3))
        self.assertEqual(p.store["battery_charge_daily_kwh"], 0.3)
        self.assertFalse(p.store["energy_day_partial"])

    def test_within_a_day_a_missed_read_still_keeps_the_last_figure(self):
        p = DE._mk(self.tmp)
        drop = ("batteryChargeLifetimeKwh",)
        with patch.object(plugin, "_local_today_str", return_value=DE.D1):
            p._observe_energy_counters(DE._data(read_at=DE.MID_D1 + 20, drop=drop, daily_chg=2.0))
            p._observe_energy_counters(DE._data(read_at=DE.MID_D1 + 60, drop=drop))
        self.assertEqual(p.store["battery_charge_daily_kwh"], 2.0)
        self.assertFalse(p.store["energy_day_partial"])


# ================================================================
# Finding 119 - from_dict keeps its promise never to raise
# ================================================================

class TestDailyEnergyReadsADamagedFile(unittest.TestCase):

    @staticmethod
    def _saved(**anchor):
        base = {"values": {"pv": 7600.0, "home": 4000.0}, "sources": {"pv": "midnight"},
                "soc_pct": 55.0, "captured_at": 1_800_000_000.0, "provisional": False}
        base.update(anchor)
        return {"today_date": "2026-09-04", "anchors": {"2026-09-04": base},
                "latest": {"pv": {"kwh": 7610.0, "read_at": 1_800_000_500.0}}}

    def test_a_capture_time_that_is_not_a_number_does_not_raise(self):
        for bad in ("yesterday", [1, 2], {"at": 1}, float("nan")):
            with self.subTest(captured_at=bad):
                obj = daily_energy.DailyEnergy.from_dict(self._saved(captured_at=bad))
                anchor = obj.anchors["2026-09-04"]
                self.assertEqual(anchor["captured_at"], 0.0)
                self.assertEqual(anchor["values"]["pv"], 7600.0)     # the day is kept
                self.assertEqual(obj.today()["values"]["pv"], 10.0)

    def test_a_battery_level_that_is_not_a_number_is_no_reading(self):
        for bad in ("half", [50], True):
            with self.subTest(soc_pct=bad):
                obj = daily_energy.DailyEnergy.from_dict(self._saved(soc_pct=bad))
                self.assertIsNone(obj.anchors["2026-09-04"]["soc_pct"])

    def test_good_values_come_back_as_they_were(self):
        obj = daily_energy.DailyEnergy.from_dict(self._saved())
        anchor = obj.anchors["2026-09-04"]
        self.assertEqual(anchor["soc_pct"], 55.0)
        self.assertEqual(anchor["captured_at"], 1_800_000_000.0)


# ================================================================
# Finding 142 - how long the inverter was silent
# ================================================================

class TestTheModbusRecoveryLineSaysHowLong(unittest.TestCase):

    @staticmethod
    def _line(start, minutes, fails=4):
        return plugin._modbus_recovery_line(
            fails, start.timestamp(), start.timestamp() + minutes * 60)

    def test_it_gives_the_length_the_times_and_the_attempts(self):
        line = self._line(_london(2026, 12, 6, 11, 40), 12)
        self.assertIn("12 minutes", line)
        self.assertIn("from 11:40am to 11:52am", line)
        self.assertIn("four failed attempts", line)
        self.assertIn("outside both", line)
        _is_plain(self, line)

    def test_an_outage_in_the_peak_says_so(self):
        line = self._line(_london(2026, 12, 6, 15, 55), 12)
        self.assertIn("overlapped the 4pm to 7pm peak", line)
        self.assertNotIn("cheap window", line)

    def test_an_outage_in_the_cheap_window_says_so(self):
        line = self._line(_london(2026, 7, 6, 4, 50), 5)      # in summer time
        self.assertIn("overlapped the 2am to 5am cheap window", line)

    def test_an_outage_that_ends_as_a_window_opens_did_not_touch_it(self):
        self.assertIn("outside both", self._line(_london(2026, 12, 6, 15, 30), 30))

    def test_a_long_one_names_both_and_the_days(self):
        line = self._line(_london(2026, 12, 5, 23, 0), 18 * 60, fails=14)
        self.assertIn("the 2am to 5am cheap window and the 4pm to 7pm peak", line)
        self.assertIn("on Saturday", line)
        self.assertIn("on Sunday", line)
        self.assertIn("14 failed attempts", line)

    def test_one_failed_attempt_is_singular(self):
        self.assertIn("one failed attempt)", self._line(_london(2026, 12, 6, 11, 40), 1, fails=1))

    def test_with_no_start_time_it_does_not_invent_a_length(self):
        line = plugin._modbus_recovery_line(3, None, 1_800_000_000.0)
        self.assertIn("not known", line)
        _is_plain(self, line)


class TestTheOutageIsTimedFromItsFirstFailure(unittest.TestCase):

    def test_the_plugin_logs_the_length_when_the_inverter_answers_again(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.store = defaultdict(lambda: None, modbus_consecutive_failures=0, last_modbus=0.0,
                              power_cut_events=[])
        p.latest_inverter_data = {}
        p._update_inverter_device_offline = MagicMock()
        for name in ("_house_cost_step", "_update_inverter_device", "_update_energy_accumulators",
                     "_observe_energy_counters", "_track_energy_extremes"):
            setattr(p, name, MagicMock())
        start = _london(2026, 12, 6, 16, 10)
        log = MagicMock()
        with patch.object(plugin, "log", log):
            with _ClockAt(start):
                p._apply_modbus_result(None)
            with _ClockAt(start + timedelta(minutes=2)):
                p._apply_modbus_result(None)
            self.assertEqual(p.store["modbus_first_failure_at"], start.timestamp())
            with _ClockAt(start + timedelta(minutes=9)):
                try:
                    p._apply_modbus_result({"gridStatus": "On-grid", "batterySoc": 50.0})
                except Exception:                           # noqa: BLE001
                    pass        # what follows the recovery line is not under test here
        said = [line for line in _lines(log) if "answering again" in line]
        self.assertEqual(len(said), 1)
        self.assertIn("9 minutes", said[0])
        self.assertIn("two failed attempts", said[0])
        self.assertIn("the 4pm to 7pm peak", said[0])
        self.assertIsNone(p.store["modbus_first_failure_at"])


# ================================================================
# Finding 143 - how the main loop is keeping time
# ================================================================

class _LoopOwner:
    StopThread = type("StopThread", (Exception,), {})

    def __init__(self):
        self.logger = MagicMock()
        self.store  = {}


def _said(logger_method, needle="[Tick]"):
    return [str(c.args[0]) for c in logger_method.call_args_list if needle in str(c.args[0])]


class TestTheDailyTickSummary(unittest.TestCase):

    def setUp(self):
        self.owner  = _LoopOwner()
        self.stages = tick_stages.TickStages(self.owner)

    def _day(self, day, times, slow_stage=None):
        for i, seconds in enumerate(times):
            if slow_stage and seconds == max(times):
                self.stages.note_stage_time(slow_stage, seconds - 0.5)
            self.stages.note_stage_time("battery manager", 0.2)
            self.stages.note_tick(seconds, 1000.0 + i * 10, day, "")

    def test_nothing_is_said_during_the_day(self):
        self._day("2026-12-06", [1.0] * 50)
        self.assertEqual(_said(self.owner.logger.info), [])

    def test_one_line_is_said_when_the_day_changes(self):
        self._day("2026-12-06", [1.0] * 94 + [2.0] * 5 + [9.5], slow_stage="inverter poll")
        self.stages.note_tick(1.0, 5000.0, "2026-12-07", "")
        said = _said(self.owner.logger.info)
        self.assertEqual(len(said), 1)
        line = said[0]
        self.assertIn("On 6 December", line)
        self.assertIn("100 passes", line)
        self.assertIn("The longest took 9.5 seconds", line)
        self.assertIn("95 in every 100 took 2 seconds or less", line)
        self.assertIn("the inverter poll, at 9 seconds", line)
        self.assertIn("None took longer than 30 seconds", line)
        _is_plain(self, line)

    def test_the_day_the_plugin_started_in_is_named_as_a_part_day(self):
        self._day("2026-12-06", [1.0] * 3)
        self._day("2026-12-07", [1.0] * 3)
        self._day("2026-12-08", [1.0])
        first, second = _said(self.owner.logger.info)
        self.assertIn("after the plugin started", first)
        self.assertNotIn("after the plugin started", second)

    def test_slow_passes_are_counted_in_the_line(self):
        for i, (seconds, holding) in enumerate(((40.0, "the Flux controller"), (35.0, ""),
                                                (1.0, ""))):
            self.stages.note_tick(seconds, 1000.0 + i * 700, "2026-12-06", holding)
        self.stages.note_tick(1.0, 9000.0, "2026-12-07", "")
        line = _said(self.owner.logger.info)[0]
        self.assertIn("2 of them took longer than 30 seconds, 1 while", line)

    def test_a_figure_that_is_not_a_time_is_ignored_and_never_raises(self):
        for bad in (None, "slow", float("nan"), float("inf"), -1.0, [3.0]):
            self.stages.note_tick(bad, 1000.0, "2026-12-06", "")
        self.stages.note_tick(1.0, 2000.0, "2026-12-07", "")
        self.assertEqual(_said(self.owner.logger.info), [])     # no passes to report


class TestASlowPassWhileTheInverterIsHeld(unittest.TestCase):

    def setUp(self):
        self.owner  = _LoopOwner()
        self.stages = tick_stages.TickStages(self.owner)

    def _warned(self):
        return _said(self.owner.logger.warning)

    def test_it_warns_and_names_the_stage_that_took_the_time(self):
        self.stages.note_stage_time("storm watch", 61.0)
        self.stages.note_stage_time("battery manager", 0.4)
        self.stages.note_tick(63.0, 1000.0, "2026-12-06", "the Flux controller")
        warned = self._warned()
        self.assertEqual(len(warned), 1)
        self.assertIn("63 seconds while the Flux controller held the inverter", warned[0])
        self.assertIn("the storm watch stage, which took 61 seconds", warned[0])
        _is_plain(self, warned[0])

    def test_a_slow_pass_with_nothing_holding_the_inverter_is_not_a_warning(self):
        self.stages.note_tick(45.0, 1000.0, "2026-12-06", "")
        self.assertEqual(self._warned(), [])

    def test_a_pass_of_a_minute_or_less_is_not_warned_about(self):
        self.stages.note_tick(48.6, 1000.0, "2026-12-06", "the Flux controller")
        self.stages.note_tick(60.0, 2000.0, "2026-12-06", "an Axle window")
        self.assertEqual(self._warned(), [])

    def test_a_pass_of_exactly_thirty_seconds_is_not_counted_for_the_day(self):
        self.stages.note_tick(30.0, 1000.0, "2026-12-06", "the Flux controller")
        self.stages.note_tick(1.0, 2000.0, "2026-12-07", "")
        self.assertIn("None took longer than 30 seconds", _said(self.owner.logger.info)[0])

    def test_a_pass_too_short_to_warn_about_is_still_counted_for_the_day(self):
        self.stages.note_tick(48.6, 1000.0, "2026-12-06", "the Flux controller")
        self.stages.note_tick(1.0, 2000.0, "2026-12-07", "")
        line = _said(self.owner.logger.info)[0]
        self.assertIn("1 of them took longer than 30 seconds, 1 while", line)

    def test_it_warns_at_most_once_in_ten_minutes_and_then_counts_the_rest(self):
        for i in range(4):
            self.stages.note_tick(70.0, 1000.0 + i * 60, "2026-12-06", "an Axle window")
        self.assertEqual(len(self._warned()), 1)
        self.stages.note_tick(70.0, 1000.0 + 601, "2026-12-06", "an Axle window")
        warned = self._warned()
        self.assertEqual(len(warned), 2)
        self.assertIn("3 more slow passes went unreported", warned[1])

    def test_one_stage_time_does_not_leak_into_the_next_pass(self):
        self.stages.note_stage_time("storm watch", 31.0)
        self.stages.note_tick(1.0, 1000.0, "2026-12-06", "")
        self.stages.note_tick(70.0, 1010.0, "2026-12-06", "the Flux controller")
        self.assertNotIn("storm watch", self._warned()[0])


class TestTheLoopReportsEachPass(TK._RealPlugin):

    def _run(self, ticks, tick=None):
        p = self.p
        p._tick = tick or MagicMock()
        sleeps = []

        def sleep(_seconds):
            sleeps.append(_seconds)
            if len(sleeps) >= ticks:
                raise p.StopThread()
        p.sleep = sleep
        p.runConcurrentThread()
        return tick_stages.for_plugin(p)

    def test_every_pass_is_counted(self):
        stages = self._run(4)
        self.assertEqual(len(stages._tick_times), 4)

    def test_the_stages_of_a_real_tick_are_timed(self):
        p = self.p
        seen = {}
        real_note = tick_stages.TickStages.note_tick

        def note(stages, seconds, now, day, holding=""):
            seen.update(stages._pass_stages)
            return real_note(stages, seconds, now, day, holding)

        for name in TK.TICK_ORDER:
            setattr(p, name, MagicMock(name=name, return_value=None))
        with patch.object(tick_stages.TickStages, "note_tick", note), \
                patch.object(plugin, "_ensure_plugin_log", MagicMock()):
            p.sleep = MagicMock(side_effect=p.StopThread())
            p.runConcurrentThread()
        self.assertIn("inverter poll", seen)
        self.assertIn("Flux supervisor", seen)
        self.assertNotIn("tick", seen)

    def test_a_fault_in_the_health_record_cannot_stop_the_loop(self):
        with patch.object(tick_stages.TickStages, "_note_tick",
                          side_effect=RuntimeError("the record broke")):
            self._run(3)
        self.assertEqual(self.p._tick.call_count, 3)

    def test_who_holds_the_inverter_is_passed_on(self):
        p = self.p
        p._flux_owns_control = lambda: True
        self.assertEqual(plugin._who_holds_the_inverter(p), "the Flux controller")
        p._flux_owns_control = lambda: False
        p.store["vpp_state"] = plugin.VPP_ACTIVE
        self.assertEqual(plugin._who_holds_the_inverter(p), "an Axle window")
        p.store["vpp_state"] = plugin.VPP_ANNOUNCED
        self.assertEqual(plugin._who_holds_the_inverter(p), "")
        p.store["vpp_state"] = plugin.VPP_IDLE
        self.assertEqual(plugin._who_holds_the_inverter(p), "")


# ================================================================
# The dashboard server: findings 82, 83, 85, 86, 129 and 130
# ================================================================

DASH_TOKEN = "dash-token-for-tests"


def _dash_handler(client_ip="127.0.0.1", path="/api/status", headers=None,
                  token=DASH_TOKEN, plugin_ref=None):
    """A request handler with no socket; what it sends is kept in `.sent`."""
    h = object.__new__(web_dashboard._DashboardHandler)
    h.client_address = (client_ip, 51000)
    h.path = path
    h.headers = WD._Headers(headers or {})
    h._auth_token = token
    h._plugin_ref = plugin_ref
    h.sent = []
    h._send = lambda code, ctype, body, extra=None: h.sent.append(
        (code, ctype, body, list(extra or ())))
    return h


def _cookies(handler):
    return [value for _, _, _, extra in handler.sent
            for name, value in extra if name == "Set-Cookie"]


class TestAFailedStatusIsSentAsAFailure(unittest.TestCase):
    """82 and 129: a status that could not be built is HTTP 500, with fixed words."""

    DETAIL = "boom in /Users/somebody/private/file"

    def setUp(self):
        web_dashboard._DashboardHandler._failures_said.clear()
        self.p = TC._mk_plugin()
        self.p._tariff_sides_payload = MagicMock(side_effect=RuntimeError(self.DETAIL))

    def test_the_producer_no_longer_hides_the_fault_in_a_good_answer(self):
        with self.assertRaises(RuntimeError):
            self.p.get_dashboard_data()

    def test_the_web_server_answers_500_and_keeps_the_detail_to_the_log(self):
        # Batch H, point 14: the reply says the reason is in the event log, so
        # it must be logged on the PLUGIN'S logger, the one Indigo gives the
        # event-log handler. It went to a logger of the module's own
        # ("Sigenergy") that nothing listens to, and this test asked for that.
        h = _dash_handler(plugin_ref=self.p)
        with self.assertNoLogs("Sigenergy", level="DEBUG"):
            h.do_GET()
        code, ctype, body, _ = h.sent[0]
        self.assertEqual(code, 500)
        self.assertEqual(ctype, "application/json")
        answer = json.loads(body)
        self.assertTrue(answer["error"])
        self.assertIn("event log", answer["error"])
        self.assertNotIn("boom", body.decode())
        self.assertNotIn("/Users/", body.decode())
        said = [str(c.args[0]) for c in self.p.logger.warning.call_args_list]
        self.assertEqual(len(said), 1)
        self.assertIn(self.DETAIL, said[0])
        self.assertIn("/api/status", said[0])
        self.assertTrue(said[0].isascii())

    def test_a_fault_that_repeats_is_warned_of_once_not_at_every_poll(self):
        for _ in range(4):
            h = _dash_handler(plugin_ref=self.p)
            h.do_GET()
            self.assertEqual(h.sent[0][0], 500)
        self.assertEqual(self.p.logger.warning.call_count, 1)
        self.assertEqual(self.p.logger.debug.call_count, 3)      # the rest at debug

    def test_the_reason_reaches_a_handler_on_the_plugins_logger(self):
        """With a real logger in the plugin's place: the line arrives at a
        handler on it, as it does at Indigo's event-log handler."""
        seen = []

        class _Keep(logging.Handler):
            def emit(self, record):
                seen.append((record.levelname, record.getMessage()))
        real = logging.Logger("Plugin")              # not registered: nothing else shares it
        real.addHandler(_Keep())
        self.p.logger = real
        _dash_handler(plugin_ref=self.p).do_GET()
        self.assertEqual([level for level, _ in seen], ["WARNING"])
        self.assertIn(self.DETAIL, seen[0][1])

    def test_with_no_plugin_to_ask_the_logger_is_still_the_plugins(self):
        self.assertEqual(web_dashboard._plugin_logger(None).name, "Plugin")
        self.assertIs(web_dashboard._plugin_logger(self.p), self.p.logger)
        self.assertEqual(
            web_dashboard._plugin_logger(types.SimpleNamespace(logger=None)).name, "Plugin")

    def test_a_dashboard_that_refuses_to_start_says_so_where_it_is_read(self):
        dash = web_dashboard.WebDashboard(self.p, port=0, bind_host="", auth_token="")
        with self.assertNoLogs("Sigenergy", level="DEBUG"):
            dash.start()
        self.assertIsNone(dash._server)
        said = [str(c.args[0]) for c in self.p.logger.error.call_args_list]
        self.assertEqual(len(said), 1)
        self.assertIn("NOT started", said[0])

    def test_a_page_that_could_not_be_read_is_said_when_the_dashboard_starts(self):
        """It was said when the module was loaded, before the plugin's logger had
        anywhere to send it."""
        dash = web_dashboard.WebDashboard(self.p, port=0, bind_host="", auth_token="")
        with patch.object(web_dashboard, "_PAGE_LOAD_FAULT", "no such file"):
            dash.start()
        said = [str(c.args[0]) for c in self.p.logger.warning.call_args_list]
        self.assertEqual(len(said), 1)
        self.assertIn("dashboard.html could not be read", said[0])
        self.assertIn("no such file", said[0])
        self.p.logger.warning.reset_mock()
        with patch.object(web_dashboard, "_PAGE_LOAD_FAULT", ""):
            dash.start()
        self.p.logger.warning.assert_not_called()

    def test_a_good_status_is_still_200(self):
        self.p._tariff_sides_payload = MagicMock(return_value={})
        h = _dash_handler(plugin_ref=self.p)
        h.do_GET()
        self.assertEqual(h.sent[0][0], 200)
        self.assertIn("battery", json.loads(h.sent[0][2]))


class TestATunnelVisitorKeepsTheToken(unittest.TestCase):
    """83: the cookie goes to whoever had to show the token, tunnel visitors too."""

    TUNNEL = {"Host": "dash.example.com", "Cf-Connecting-Ip": "203.0.113.9"}

    def test_a_visitor_through_a_tunnel_on_this_mac_is_given_the_cookie(self):
        h = _dash_handler(path=f"/?token={DASH_TOKEN}", headers=self.TUNNEL)
        h.do_GET()
        self.assertEqual(h.sent[0][0], 200)
        cookies = _cookies(h)
        self.assertEqual(len(cookies), 1)
        self.assertIn(f"{web_dashboard.AUTH_COOKIE}={DASH_TOKEN}", cookies[0])
        self.assertIn("HttpOnly", cookies[0])

    def test_the_pages_next_poll_then_passes_on_the_cookie_alone(self):
        headers = dict(self.TUNNEL, Cookie=f"{web_dashboard.AUTH_COOKIE}={DASH_TOKEN}")
        h = _dash_handler(headers=headers, plugin_ref=WD._StubPlugin())
        h.do_GET()
        self.assertEqual(h.sent[0][0], 200)

    def test_a_tunnel_visitor_with_no_token_is_still_refused(self):
        h = _dash_handler(path="/", headers=self.TUNNEL)
        h.do_GET()
        self.assertEqual(h.sent[0][0], 401)
        self.assertEqual(_cookies(h), [])

    def test_this_machines_own_browser_is_not_handed_the_token(self):
        h = _dash_handler(path="/", headers={"Host": "127.0.0.1:8179"})
        h.do_GET()
        self.assertEqual(h.sent[0][0], 200)
        self.assertEqual(_cookies(h), [])

    def test_a_visitor_from_the_network_is_given_it_as_before(self):
        h = _dash_handler(client_ip="192.168.1.77", path=f"/?token={DASH_TOKEN}",
                          headers={"Host": "192.168.1.10:8179"})
        h.do_GET()
        self.assertEqual(len(_cookies(h)), 1)

    def test_no_token_set_means_no_cookie(self):
        h = _dash_handler(path="/", headers=self.TUNNEL, token="")
        h.do_GET()
        self.assertEqual(_cookies(h), [])


class TestMoreForwardedRequestsAreSeenAsForwarded(unittest.TestCase):
    """129: a request a proxy passed on is not this machine's own, whatever it says."""

    def test_each_forwarding_header_takes_the_loopback_trust_away(self):
        for name, value in (("X-Forwarded-For", "203.0.113.9"),
                            ("Forwarded", "for=203.0.113.9"),
                            ("X-Real-Ip", "203.0.113.9"),
                            ("Cf-Visitor", '{"scheme":"https"}'),
                            ("Via", "1.1 proxy")):
            with self.subTest(header=name):
                h = _dash_handler(headers={"Host": "localhost:8179", name: value})
                self.assertFalse(h._authorised())
                h = _dash_handler(headers={"Host": "localhost:8179", name: value,
                                           "Authorization": f"Bearer {DASH_TOKEN}"})
                self.assertTrue(h._authorised())

    def test_the_dashboards_plugins_own_request_still_needs_no_token(self):
        h = _dash_handler(headers={"Host": "127.0.0.1:8179",
                                   "User-Agent": "Dashboards/3.76.2",
                                   "Accept-Encoding": "identity",
                                   "Connection": "close"})
        self.assertTrue(h._authorised())


class TestAStatusRequestNeverGoesToOctopus(unittest.TestCase):
    """85: the page's poll is answered from what is already held."""

    LEDGER = {"elec": {"standing_p": 50.0, "unit_p": 27.0, "tariff_code": "E-1R-FLUX",
                       "display_name": "Octopus Flux Import"},
              "export": {"unit_p": 15.0, "display_name": "Octopus Flux Export"},
              "gas": None, "balance_gbp": 12.5}

    def setUp(self):
        self.p = TC._mk_plugin()
        self.p.data_dir = _tmpdirs.mkdtemp()
        api = plugin.OctopusAPI("sk_test_key", "A-TEST0000", "1" * 13, "S1",
                                data_dir=self.p.data_dir, logger=MagicMock())
        api._financials_cache = dict(self.LEDGER)
        api._financials_cache_at = 1.0              # long past its 30 minutes
        api._get_kraken_token = MagicMock(return_value=None)
        api._record_request = MagicMock(return_value=False)
        self.p.octopus = self.api = api

    def test_the_status_is_built_without_a_call_and_from_the_kept_ledger(self):
        d = self.p.get_dashboard_data()
        self.assertEqual(self.api._get_kraken_token.call_count, 0)
        self.assertEqual(d["tariff"]["import_side"]["name"], "Octopus Flux Import")

    def test_the_calendar_is_built_without_a_call(self):
        self.p.get_dashboard_calendar("2026")
        self.assertEqual(self.api._get_kraken_token.call_count, 0)

    def test_with_nothing_kept_yet_it_answers_without_one_and_still_does_not_call(self):
        self.api._financials_cache = None
        d = self.p.get_dashboard_data()
        self.assertEqual(self.api._get_kraken_token.call_count, 0)
        self.assertEqual(d["tariff"]["import_side"]["name"], "")

    def test_the_plugins_own_thread_still_refreshes_when_the_ledger_is_old(self):
        self.p.get_dashboard_data()
        self.api.get_account_financials()
        self.assertEqual(self.api._get_kraken_token.call_count, 1)

    def test_a_status_that_fails_does_not_leave_its_thread_barred(self):
        self.p._tariff_sides_payload = MagicMock(side_effect=RuntimeError("no"))
        with self.assertRaises(RuntimeError):
            self.p.get_dashboard_data()
        self.api.get_account_financials()
        self.assertEqual(self.api._get_kraken_token.call_count, 1)

    def test_another_thread_is_not_barred_while_a_status_is_being_built(self):
        seen = []

        def slow_payload(_rate):
            other = threading.Thread(
                target=lambda: (self.api.get_account_financials(),
                                seen.append(self.api._get_kraken_token.call_count)))
            other.start()
            other.join(5)
            return {}
        self.p._tariff_sides_payload = slow_payload
        self.p.get_dashboard_data()
        self.assertEqual(seen, [1])

    def test_a_forced_refresh_is_never_held_back(self):
        was = plugin._octopus_memory_only(True)
        try:
            self.api.get_account_financials(force=True)
        finally:
            plugin._octopus_memory_only(was)
        self.assertEqual(self.api._get_kraken_token.call_count, 1)


class TestTheDashboardTokenFile(unittest.TestCase):
    """86: private from the moment it exists, and one token even if it cannot be kept."""

    def _plugin(self, data_dir):
        p = TC._mk_plugin()
        p.data_dir = data_dir
        return p

    def setUp(self):
        self._umask = os.umask(0o022)
        self.addCleanup(os.umask, self._umask)

    def test_the_file_is_never_readable_by_others_even_before_any_chmod(self):
        data_dir = _tmpdirs.mkdtemp()
        with patch.object(os, "chmod", MagicMock()):
            token = self._plugin(data_dir)._resolve_dashboard_token()
        path = os.path.join(data_dir, "dashboard_token.txt")
        self.assertEqual(os.stat(path).st_mode & 0o077, 0)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), token)

    def test_a_blank_file_left_readable_is_replaced_by_a_private_one(self):
        data_dir = _tmpdirs.mkdtemp()
        path = os.path.join(data_dir, "dashboard_token.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n")
        os.chmod(path, 0o644)
        token = self._plugin(data_dir)._resolve_dashboard_token()
        self.assertTrue(token)
        self.assertEqual(os.stat(path).st_mode & 0o077, 0)
        self.assertEqual(self._plugin(data_dir)._resolve_dashboard_token(), token)

    def test_no_half_written_file_is_left_beside_it(self):
        data_dir = _tmpdirs.mkdtemp()
        self._plugin(data_dir)._resolve_dashboard_token()
        self.assertEqual(os.listdir(data_dir), ["dashboard_token.txt"])

    def test_a_token_that_cannot_be_saved_stays_the_same_token(self):
        p = self._plugin(os.path.join(_tmpdirs.mkdtemp(), "no", "such", "folder"))
        with patch.object(plugin, "log") as log:
            first = p._resolve_dashboard_token()
            second = p._resolve_dashboard_token()
            third = p._resolve_dashboard_token()
        self.assertTrue(first)
        self.assertEqual({first, second, third}, {first})
        warnings = _lines(log, "WARNING")
        self.assertEqual(len(warnings), 1, warnings)
        self.assertNotIn(first, warnings[0])
        self.assertTrue(warnings[0].isascii())

    def test_the_link_shown_matches_the_token_the_server_was_given(self):
        p = self._plugin(os.path.join(_tmpdirs.mkdtemp(), "no", "such", "folder"))
        p.pluginPrefs = {"dashboardBind": "all", "dashboardHost": "192.168.1.10"}
        with patch.object(plugin, "log"):
            running = p._resolve_dashboard_token()
            self.assertIn(f"?token={running}", p._dashboard_url())


class TestOpeningTheDashboardsHub(unittest.TestCase):
    """130: the menu opens the hub with no key in the address."""

    def test_no_key_is_put_in_the_address_the_browser_is_given(self):
        p = TC._mk_plugin()
        opened = []
        fake = types.SimpleNamespace(open=lambda url, new=0: opened.append(url) or True)
        with patch.object(plugin, "INDIGO_URL", "http://192.168.1.10:8176/"), \
                patch.object(plugin, "INDIGO_API_KEY", "full-control-key", create=True), \
                patch.object(plugin, "CLAUDEBRIDGE_BEARER_TOKEN", "bridge-key", create=True), \
                patch.dict(sys.modules, {"webbrowser": fake}), \
                patch.object(plugin, "log") as log:
            self.assertTrue(p.menuOpenDashboard())
        self.assertEqual(opened, ["http://192.168.1.10:8176/public/dashboards/index.html"])
        everything = " ".join(opened + _lines(log))
        self.assertNotIn("full-control-key", everything)
        self.assertNotIn("bridge-key", everything)
        self.assertNotIn("api-key", everything)

    def test_with_no_server_address_it_still_opens_its_own_page(self):
        p = TC._mk_plugin()
        opened = []
        fake = types.SimpleNamespace(open=lambda url, new=0: opened.append(url) or True)
        with patch.object(plugin, "INDIGO_URL", ""), \
                patch.dict(sys.modules, {"webbrowser": fake}), \
                patch.object(plugin, "log"):
            p.menuOpenDashboard()
        self.assertEqual(opened, [f"http://127.0.0.1:{plugin.WEB_DASHBOARD_PORT}/"])


# ================================================================
# The dialog: findings 89, 131, 132 and 133
# ================================================================

def _config_fields():
    root = ET.parse(os.path.join(BUNDLE, "PluginConfig.xml")).getroot()
    return {f.get("id"): f for f in root.iter("Field")}


class TestTheConfigureDialog(unittest.TestCase):

    def test_a_note_about_a_hidden_field_is_hidden_with_it(self):
        """89: the paragraph that explains a field shows only when the field does."""
        fields = _config_fields()
        checked = 0
        for field_id, field in fields.items():
            if not (field_id.startswith("label_") and field_id.endswith("_info")):
                continue
            about = fields.get(field_id[len("label_"):-len("_info")])
            if about is None or not about.get("visibleBindingId"):
                continue
            checked += 1
            with self.subTest(note=field_id):
                self.assertEqual(field.get("visibleBindingId"), about.get("visibleBindingId"))
                self.assertEqual(field.get("visibleBindingValue"),
                                 about.get("visibleBindingValue"))
        self.assertGreaterEqual(checked, 4)     # the four Axle notes, at least

    def test_the_four_axle_notes_follow_the_axle_tick_box(self):
        fields = _config_fields()
        for field_id in ("label_axleVppRatePerKwh_info", "label_axleScanMail_info",
                         "label_axleReadAccount_info", "label_ledgerStaleDays_info"):
            with self.subTest(note=field_id):
                self.assertEqual(fields[field_id].get("visibleBindingId"), "axleEnabled")
                self.assertEqual(fields[field_id].get("visibleBindingValue"), "true")

    def test_a_key_typed_into_the_dialog_is_not_shown_on_screen(self):
        """131: each credential box masks what is typed."""
        fields = _config_fields()
        for field_id in ("octopusApiKey", "axleApiKey", "dashboardToken",
                         "pushoverUserToken"):
            with self.subTest(field=field_id):
                self.assertEqual(fields[field_id].get("type"), "textfield")
                self.assertEqual(fields[field_id].get("secure"), "true")

    def test_no_other_box_is_masked(self):
        fields = _config_fields()
        masked = sorted(i for i, f in fields.items() if f.get("secure"))
        self.assertEqual(masked, ["axleApiKey", "dashboardToken", "octopusApiKey",
                                  "pushoverUserToken"])

    def test_the_comparison_menu_item_names_no_fixed_targets(self):
        """132: both targets can be set, so the menu cannot promise 90 against 95."""
        root = ET.parse(os.path.join(BUNDLE, "MenuItems.xml")).getroot()
        item = [m for m in root.iter("MenuItem")
                if m.get("id") == "menuShowSolarOverflowShadow"]
        self.assertEqual(len(item), 1)
        name = item[0].findtext("Name")
        self.assertFalse(any(ch.isdigit() for ch in name), name)
        self.assertIn("Comparison", name)
        self.assertEqual(item[0].findtext("CallbackMethod"), "menuShowSolarOverflowShadow")
        self.assertTrue(callable(getattr(plugin.Plugin, "menuShowSolarOverflowShadow")))

    def test_the_comparison_note_says_the_two_targets_must_differ(self):
        fields = _config_fields()
        note = fields["solarOverflowShadowInfo"].findtext("Label")
        live = fields["solarOverflowTargetSoc"].get("defaultValue")
        shadow = fields["solarOverflowShadowTargetSoc"].get("defaultValue")
        if live == shadow:
            # Then the note must not claim the default compares against 95.
            self.assertNotIn("95", note)
        self.assertIn("differ", note)


class TestTheNightlyChargeCapIsNotAHiddenSetting(unittest.TestCase):
    """133: nothing in the dialog sets it, so a stray saved value cannot move it."""

    def _site(self, prefs):
        p = TC._mk_plugin()
        p.pluginPrefs = prefs
        p._wear_p_per_kwh = lambda: 0.0
        p._flux_planner_floor_pct = lambda: 15.0
        return p._flux_site()

    def test_a_value_left_in_the_saved_settings_is_not_read(self):
        self.assertEqual(self._site({"fluxMaxChargeSocPct": "60"}).max_charge_soc_pct, 100.0)

    def test_with_nothing_saved_it_is_100_as_before(self):
        self.assertEqual(self._site({}).max_charge_soc_pct, 100.0)

    def test_the_dialog_has_no_such_field(self):
        self.assertNotIn("fluxMaxChargeSocPct", _config_fields())


# ================================================================
# Tidy-ups: findings 107 and 108, 109, 139 and 140
# ================================================================

class TestTheSnapshotBuilderIsDocumented(unittest.TestCase):
    """107 and 108: the description is the function's own, not a stray string."""

    def test_the_builder_has_its_docstring(self):
        doc = plugin.Plugin._build_manager_snapshot.__doc__
        self.assertTrue(doc and "snapshot" in doc, doc)


class _PeakRaw:
    inverter_max_w = 10000


class TestTheExecutorsPeakWindowIsThePlanners(unittest.TestCase):
    """109: the sale window the executor allows is the one the planner plans in."""

    def setUp(self):
        self.ex = flux_execution.FluxExecutor(
            _PeakRaw(), os.path.join(_tmpdirs.mkdtemp(), "journal.json"),
            baseline_charge_w=10000, baseline_discharge_w=10000)

    def _refused(self, hh, mm, ss=0, lease_s=5):
        """True when a sale asked for at that London time is outside the window."""
        now = datetime(2026, 12, 7, hh, mm, ss, tzinfo=london_tz())
        target = flux_execution.FluxTarget(
            now, now + timedelta(seconds=lease_s), now, now + timedelta(seconds=lease_s),
            5, 0, 4000, 100.0, 15.0)
        try:
            self.ex._valid_target(target, now)
        except ValueError as exc:
            self.assertIn("outside Flux peak window", str(exc))
            return True
        return False

    def test_the_window_is_4pm_to_7pm_as_before(self):
        self.assertTrue(self._refused(15, 59, 59))
        self.assertFalse(self._refused(16, 0))
        self.assertFalse(self._refused(18, 59, 50))
        self.assertTrue(self._refused(18, 59, 58))      # its lease would pass 7pm
        self.assertTrue(self._refused(19, 0))

    def test_the_executor_holds_the_planners_own_times(self):
        self.assertIs(flux_execution.FLUX_PEAK_START, flux_strategy.FLUX_PEAK_START)
        self.assertIs(flux_execution.FLUX_PEAK_END, flux_strategy.FLUX_PEAK_END)

    def test_a_peak_that_starts_on_the_half_hour_is_followed(self):
        with patch.object(flux_execution, "FLUX_PEAK_START", dtime(16, 30)):
            self.assertTrue(self._refused(16, 10))
            self.assertTrue(self._refused(16, 29, 59))
            self.assertFalse(self._refused(16, 30))

    def test_a_peak_that_ends_on_the_half_hour_is_followed(self):
        with patch.object(flux_execution, "FLUX_PEAK_END", dtime(18, 30)):
            self.assertFalse(self._refused(18, 29, 50))
            self.assertTrue(self._refused(18, 29, 58))  # its lease would pass 6:30pm
            self.assertTrue(self._refused(18, 40))


class TestTheFloodPreviewsExportRate(unittest.TestCase):
    """139: one fallback export rate, used only when the rate is not known."""

    def _preview(self, rate):
        snap = BMT._make_snapshot(
            soc_pct=70.0, export_enabled=True, corrected_tomorrow_kwh=70.0,
            now_hour=22, weekday_kwh=22.0, monday_kwh=22.0, saturday_kwh=22.0,
            sunday_kwh=22.0)
        snap = dataclasses.replace(snap, export_rate_p=rate)
        preview = bm.BatteryManager().compute_flood_preview(snap)
        self.assertTrue(preview["would_fire"])
        self.assertGreater(preview["expected_export_kwh"], 1.0)
        return preview

    def test_a_known_rate_prices_the_export(self):
        preview = self._preview(9.7)
        self.assertAlmostEqual(preview["expected_revenue_gbp"],
                               round(preview["expected_export_kwh"] * 9.7 / 100.0, 2), 2)

    def test_an_unknown_rate_uses_the_one_fallback(self):
        preview = self._preview(None)
        self.assertAlmostEqual(
            preview["expected_revenue_gbp"],
            round(preview["expected_export_kwh"] * economics.DEFAULT_EXPORT_RATE_P / 100.0, 2), 2)

    def test_a_real_rate_of_nothing_is_not_taken_for_missing(self):
        self.assertEqual(self._preview(0.0)["expected_revenue_gbp"], 0.0)

    def test_the_fallback_has_one_definition(self):
        with patch.object(economics, "DEFAULT_EXPORT_RATE_P", 7.5):
            preview = self._preview(None)
        self.assertAlmostEqual(preview["expected_revenue_gbp"],
                               round(preview["expected_export_kwh"] * 7.5 / 100.0, 2), 2)
        self.assertEqual(plugin.DEFAULT_EXPORT_RATE_P, economics.DEFAULT_EXPORT_RATE_P)
        self.assertEqual(bm.ManagerSnapshot.__dataclass_fields__["export_rate_p"].default,
                         economics.DEFAULT_EXPORT_RATE_P)


class TestTheFallbackReserveIsTheHouses(unittest.TestCase):
    """140: with the reserve setting blank or unreadable, the floor is still 15%."""

    def _plugin(self, prefs):
        p = TC._mk_plugin()
        p.pluginPrefs = prefs
        p._wear_p_per_kwh = lambda: 0.0
        p._flux_planner_floor_pct = lambda: 15.0
        return p

    def test_the_constant_and_the_dialog_agree_on_15(self):
        self.assertEqual(flux_strategy.DEFAULT_RESERVE_PCT, 15.0)
        self.assertEqual(_config_fields()["fluxReservePct"].get("defaultValue"), "15")

    def test_a_blank_setting_reads_as_15(self):
        for blank in ({}, {"fluxReservePct": ""}, {"fluxReservePct": "lots"}):
            with self.subTest(prefs=blank):
                self.assertEqual(self._plugin(blank)._flux_site().reserve_pct, 15.0)

    def test_a_saved_setting_is_still_used(self):
        self.assertEqual(self._plugin({"fluxReservePct": "22"})._flux_site().reserve_pct, 22.0)

    def test_the_fallback_is_said_once_not_at_every_pass(self):
        p = self._plugin({"fluxReservePct": ""})
        with patch.object(plugin, "log") as log:
            for _ in range(5):
                p._flux_site()
        said = [line for line in _lines(log, "WARNING") if "15%" in line]
        self.assertEqual(len(said), 1, _lines(log))
        _is_plain(self, said[0])

    def test_nothing_is_said_while_the_setting_is_readable(self):
        p = self._plugin({"fluxReservePct": "15"})
        with patch.object(plugin, "log") as log:
            p._flux_site()
        self.assertEqual(_lines(log, "WARNING"), [])

    def test_it_is_said_again_if_the_setting_goes_bad_a_second_time(self):
        p = self._plugin({"fluxReservePct": ""})
        with patch.object(plugin, "log") as log:
            p._flux_site()
            p.pluginPrefs = {"fluxReservePct": "15"}
            p._flux_site()
            p.pluginPrefs = {"fluxReservePct": "x"}
            p._flux_site()
        self.assertEqual(len([m for m in _lines(log, "WARNING") if "15%" in m]), 2)


# ================================================================
# Finding 34 - the storm feeds are read off the tick, and never for ever
# ================================================================

class _DripFeed:
    """A feed that sends one byte at a time, each a long wait apart.

    It ends after DRIP_READS bytes (batch H, point 13). It used to drip for
    ever, so a reader with its deadline taken out never came back and the suite
    hung, where it should fail: now such a reader gets to the end, far past the
    deadline, and the test's own limit on the time waited fails it.
    """

    DRIP_READS = 400           # 2,000 s at 5 s a byte, against a 30 s deadline

    def __init__(self, clock, wait_s, body=b"<feed/>"):
        self.clock, self.wait_s, self.body = clock, wait_s, body
        self.reads = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read1(self, _n=-1):
        if self.reads >= self.DRIP_READS:
            return b""
        self.reads += 1
        self.clock[0] += self.wait_s
        return b"x"

    def read(self, _n=-1):
        # What an unbounded read amounts to: the whole body, an hour later.
        self.clock[0] += 3600.0
        return self.body


class _BigFeed(_DripFeed):
    """A feed four times the size the reader allows, sent as fast as it is
    asked for. Finite for the same reason: with the size limit taken out the
    reader used to be fed for ever and the suite hung; now it reads all of it,
    and the test's count of the reads fails."""

    def __init__(self, clock, wait_s, body=b"<feed/>"):
        super().__init__(clock, wait_s, body)
        self.left = 4 * storm_watch.FEED_MAX_BYTES

    def read1(self, n=-1):
        if self.left <= 0:
            return b""
        self.reads += 1
        size = min(self.left, max(1, n))
        self.left -= size
        return b"x" * size


class TestAStormFeedCannotHangTheCheck(unittest.TestCase):

    def _fetch(self, feed_cls, check, wait_s=5.0):
        clock = [1000.0]
        feed = feed_cls(clock, wait_s)
        fake_time = types.SimpleNamespace(monotonic=lambda: clock[0])
        with patch.object(storm_watch.urllib.request, "urlopen",
                          lambda req, timeout=None: feed), \
                patch.object(storm_watch, "time", fake_time, create=True):
            level, reason = check()
        return level, reason, clock[0] - 1000.0, feed

    def test_a_feed_that_drips_is_given_up_on_and_is_not_an_all_clear(self):
        level, reason, waited, _feed = self._fetch(
            _DripFeed, lambda: storm_watch.check_storm_level(54.0, -1.0))
        self.assertIsNone(level)
        self.assertIn("unavailable", reason)
        self.assertLessEqual(waited, storm_watch.FEED_DEADLINE_S + 5.0)

    def test_the_met_office_feed_is_held_to_the_same_limit(self):
        level, reason, waited, _feed = self._fetch(
            _DripFeed, lambda: storm_watch.check_met_office_level("North East England"))
        self.assertIsNone(level)
        self.assertIn("unavailable", reason)
        self.assertLessEqual(waited, storm_watch.FEED_DEADLINE_S + 5.0)

    def test_a_feed_far_too_large_is_not_read_to_the_end(self):
        level, reason, _waited, feed = self._fetch(
            _BigFeed, lambda: storm_watch.check_storm_level(54.0, -1.0))
        self.assertIsNone(level)
        self.assertIn("unavailable", reason)
        self.assertLess(feed.reads * 65536, 3 * storm_watch.FEED_MAX_BYTES)
        self.assertGreater(feed.left, 0, "the reader went on to the end of the feed")

    def test_the_fakes_end_so_a_reader_with_no_limit_fails_and_does_not_hang(self):
        """The two tests above can only fail fast if their feeds are finite."""
        big = _BigFeed([0.0], 0.0)
        total = 0
        while True:
            chunk = big.read1(65536)
            if not chunk:
                break
            total += len(chunk)
        self.assertEqual(total, 4 * storm_watch.FEED_MAX_BYTES)
        drip = _DripFeed([0.0], 5.0)
        count = 0
        while drip.read1(65536):
            count += 1
        self.assertEqual(count, _DripFeed.DRIP_READS)
        self.assertGreater(count * 5.0, 10 * storm_watch.FEED_DEADLINE_S)

    def test_an_ordinary_feed_is_read_whole(self):
        import io
        body = (b'<feed xmlns="http://www.w3.org/2005/Atom">' + b" " * 200000 + b"</feed>")
        with patch.object(storm_watch.urllib.request, "urlopen",
                          lambda req, timeout=None: io.BytesIO(body)):
            level, _reason = storm_watch.check_storm_level(54.0, -1.0)
        self.assertEqual(level, "none")


class TestTheStormCheckRunsOffTheTick(TK._TickBase):

    def setUp(self):
        super().setUp()
        p = self.p
        if "_start_storm_watch" in vars(p):
            del p._start_storm_watch            # the real one, for these tests
        self.release = threading.Event()
        self.ran_on = []

        def slow_check():
            self.ran_on.append(threading.current_thread())
            self.release.wait(3.0)
        p._check_storm_watch = MagicMock(side_effect=slow_check)
        self.addCleanup(self._finish)

    def _finish(self):
        self.release.set()
        worker = getattr(self.p, "_storm_worker", None)
        if worker is not None:
            worker.join(5.0)

    def test_a_slow_feed_does_not_hold_the_tick(self):
        p = self.p
        started = time.monotonic()
        p._tick(TK.NOW)
        took = time.monotonic() - started
        self.assertLess(took, 1.5)
        self.assertEqual(p.store["last_storm_watch"], TK.NOW)
        for _ in range(100):
            if self.ran_on:
                break
            time.sleep(0.01)
        self.assertEqual(len(self.ran_on), 1)
        self.assertIsNot(self.ran_on[0], threading.current_thread())
        p._flux_supervisor_tick.assert_called_once()
        p._poll_modbus.assert_called_once()

    def test_a_check_still_running_is_not_started_twice(self):
        p = self.p
        self.assertTrue(p._start_storm_watch())
        self.assertFalse(p._start_storm_watch())
        self.release.set()
        p._storm_worker.join(5.0)
        self.assertTrue(p._start_storm_watch())
        p._storm_worker.join(5.0)
        self.assertEqual(p._check_storm_watch.call_count, 2)

    def test_a_check_that_could_not_start_is_tried_again_at_the_next_tick(self):
        p = self.p
        p._start_storm_watch = MagicMock(return_value=False)
        p._tick(TK.NOW)
        self.assertNotEqual(p.store["last_storm_watch"], TK.NOW)
        p._start_storm_watch = MagicMock(return_value=True)
        p._tick(TK.NOW + 10)
        self.assertEqual(p.store["last_storm_watch"], TK.NOW + 10)

    def test_a_fault_in_the_check_is_logged_and_ends_the_worker(self):
        p = self.p
        p._check_storm_watch = MagicMock(side_effect=RuntimeError("feed parser broke"))
        self.assertTrue(p._start_storm_watch())
        p._storm_worker.join(5.0)
        self.assertFalse(p._storm_worker.is_alive())
        said = [line for line in _lines(plugin.log, "ERROR") if "[Storm]" in line]
        self.assertEqual(len(said), 1, _lines(plugin.log))
        self.assertIn("feed parser broke", said[0])
        self.assertTrue(said[0].isascii())
        self.assertTrue(p._start_storm_watch())
        p._storm_worker.join(5.0)


# ============================================================
# Time zones: a London day is London's on any host
# ============================================================

class TestAgileDaysAreLondonDays(unittest.TestCase):
    """The Agile slots fetched are for London's today and tomorrow.

    get_all_monitored_rates took "today" from the host's clock. On a host set
    to a zone ahead of London that is London's tomorrow for part of every day,
    so the slot in force now was never fetched and the tariff had no price.
    """

    def _days_asked(self, london_moment):
        api = OAT._make_api()
        api._get_tracker_rates = lambda force=False: {"today_p": 21.84}
        api._get_tou_rates     = lambda key, force=False: {}
        api.get_current_tariff = lambda force=False: {"tariff_key": octopus_api.TARIFF_AGILE}
        asked = []

        def _slots(target_date=None, force=False):
            asked.append(target_date)
            return []

        api.get_agile_rates = _slots
        with patch.object(octopus_api, "london_now", return_value=london_moment):
            api.get_all_monitored_rates()
        return asked

    def test_the_days_come_from_the_london_clock(self):
        # A London moment months from the host's own date, so the two cannot
        # agree by luck whatever zone or day this runs in.
        moment = datetime(2031, 7, 1, 0, 30, tzinfo=london_tz())
        self.assertEqual(self._days_asked(moment),
                         [moment.date(), moment.date() + timedelta(days=1)])


class TestLondonBandsOnAHostInAnotherZone(unittest.TestCase):
    """Days, half-hours and dates that are London's stay London's.

    The clock is pinned to 1:40pm on Sunday 6 December 2026 in London with the
    HOST set to Auckland, where it is already 2:40am on Monday. Each of these
    read the host's clock, so on such a host they filed readings under the wrong
    half-hour, the wrong day or the wrong side of a date.
    """

    AKL  = zoneinfo.ZoneInfo("Pacific/Auckland")
    WHEN = _london(2026, 12, 6, 13, 40)

    def setUp(self):
        self.tmp = _tmpdirs.mkdtemp()

    def _pinned(self, when=None):
        return _ClockAt(when or self.WHEN, host=self.AKL)

    # ---- the consumption profile ----

    def _profile_plugin(self):
        p = DS._mk(self.tmp)
        p.store.update({"home_profile_watts_sum": [0.0] * 48, "home_profile_count": [0] * 48,
                        "home_profile_days": {}})
        return p

    def test_a_house_reading_is_filed_under_the_london_half_hour_and_day(self):
        p = self._profile_plugin()
        with self._pinned():
            p._accumulate_home_profile(500.0)
        self.assertEqual([i for i, n in enumerate(p.store["home_profile_count"]) if n], [27])
        self.assertEqual(list(p.store["home_profile_days"]), ["2026-12-06"])

    def test_the_rolling_window_ends_on_the_london_day(self):
        p = self._profile_plugin()
        first = (self.WHEN.date() - timedelta(days=plugin.PROFILE_WINDOW_DAYS)).isoformat()
        p.store["home_profile_days"] = {first: {"sum": [0.0] * 48, "count": [0] * 48}}
        with self._pinned():
            p._prune_profile_days()
        self.assertEqual(list(p.store["home_profile_days"]), [first])     # still inside it

    def test_londons_unfinished_day_is_not_measured_as_a_whole_one(self):
        p = DS._mk(self.tmp)
        p._measured_day_uplifts = lambda: (1.06, 1.2, 1.1)
        p._save_accumulators    = MagicMock()
        today = self.WHEN.date()                                          # a Sunday, half over
        with open(os.path.join(self.tmp, "daily_history.json"), "w", encoding="utf-8") as fh:
            json.dump([{"date": today.isoformat(), "home_kwh": 20.0}], fh)
        import sqlite3
        con = sqlite3.connect(os.path.join(self.tmp, "energy_timeseries.db"))
        con.execute("CREATE TABLE halfhourly (id INTEGER PRIMARY KEY, slot_start TEXT UNIQUE,"
                    " slot_end TEXT, home_kwh REAL)")
        con.executemany("INSERT INTO halfhourly (slot_start, slot_end, home_kwh) VALUES (?,?,?)",
                        DS._day_rows(today, DS._roast_day()))
        con.commit()
        con.close()
        with self._pinned(), patch.object(plugin, "log"):
            p._refresh_day_shapes()
        self.assertEqual(p.store["day_shape_days"].get(6), 0)

    # ---- the dashboard's readers of the half-hourly record ----

    def _with_a_row(self, start, end):
        p = TK._hh_plugin(self.tmp, None)
        import sqlite3
        con = sqlite3.connect(os.path.join(self.tmp, "energy_timeseries.db"))
        con.execute("INSERT INTO halfhourly (slot_start, slot_end, home_kwh) VALUES (?,?,?)",
                    (start, end, 0.4))
        con.commit()
        con.close()
        return p

    def test_the_last_24_hours_are_counted_back_from_the_london_clock(self):
        # A row that ended at 2pm yesterday in London, 23 hours 40 minutes ago.
        p = self._with_a_row("2026-12-05T13:30:00", "2026-12-05T14:00:00")
        with self._pinned():
            got = p.get_dashboard_history(hours=24)
        self.assertEqual([s["t"] for s in got["slots"]], ["2026-12-05T14:00:00"])

    def test_the_last_day_of_half_hours_is_counted_back_from_the_london_clock(self):
        p = self._with_a_row("2026-12-05T14:00:00", "2026-12-05T14:30:00")
        p._load_free_hour_ledger = lambda: {}
        with self._pinned():
            got = p.get_dashboard_halfhourly(days=1)
        self.assertIn("2026-12-05T14:00:00", json.dumps(got))

    def test_a_calendar_asked_for_no_year_shows_londons(self):
        p = DS._mk(self.tmp)
        p.latest_rates_data = {}
        p._export_rate_live_p = lambda: 15.0
        p._calendar_months_summary = lambda **kw: kw
        new_years_eve = _london(2026, 12, 31, 23, 30)                     # 2027 in Auckland
        with self._pinned(new_years_eve), patch.object(plugin, "indigo", MagicMock()):
            got = p.get_dashboard_calendar("not a year")
        self.assertEqual(got["year"], 2026)

    # ---- the Weekend Happy Hour dates ----

    def test_the_days_left_are_counted_from_the_london_date(self):
        eve = datetime.combine(plugin.HAPPY_HOUR_SCHEME_END - timedelta(days=1),
                               dtime(23, 30), tzinfo=london_tz())
        with self._pinned(eve):
            note = plugin.Plugin._happy_hour_expiry_note()
        self.assertIn("1 day left", note)

    def test_the_scheme_has_ended_when_london_says_so(self):
        p = DS._mk(self.tmp)
        p.store["happy_hour_tokens"] = 0
        after = datetime.combine(plugin.HAPPY_HOUR_SCHEME_END, dtime(0, 30), tzinfo=london_tz())
        with self._pinned(after):
            worth, why = p._happy_hour_token_verdict(plugin.HAPPY_HOUR_SCHEME_END)
        self.assertFalse(worth)
        self.assertIn("ended", why)

    # ---- an Agile day asked for with no date ----

    def test_an_agile_day_with_no_date_given_is_londons_today(self):
        api = OAT._make_api()
        asked = []
        api._find_product_code = lambda key: "PRODUCT"
        api._build_tariff_code = lambda code: "TARIFF"
        api._fetch_rate_schedule = (lambda product, tariff, day, failed_as_none=False:
                                    asked.append(day) or [])
        moment = datetime(2031, 7, 1, 0, 30, tzinfo=london_tz())
        with patch.object(octopus_api, "london_now", return_value=moment):
            api.get_agile_rates()
        self.assertEqual(asked, [moment.date()])


class TestTheForecastsMonthAndDayAreLondons(unittest.TestCase):
    """The solar forecast's "this month" and "today" come from the London clock."""

    def _forecast(self):
        f = openmeteo_forecast.OpenMeteoForecast.__new__(openmeteo_forecast.OpenMeteoForecast)
        f.logger = MagicMock()
        return f

    def test_the_bias_uses_the_records_of_londons_month(self):
        # July 2031 in London, whatever month the host is in. Three July days
        # ran 20% over forecast; three days in another month ran 20% under.
        july  = [{"month": "2030-07", "forecast_kwh": 20.0, "actual_kwh": 24.0, "factor": 1.2}] * 3
        other = [{"month": "2030-01", "forecast_kwh": 20.0, "actual_kwh": 16.0, "factor": 0.8}] * 3
        moment = datetime(2031, 7, 15, 12, 0, tzinfo=london_tz())
        got = {}
        for name, month in (("july", moment), ("january", moment.replace(month=1))):
            with patch.object(openmeteo_forecast, "london_now", return_value=month):
                got[name] = self._forecast()._compute_correction_factor(july + other)
        self.assertAlmostEqual(got["july"], 1.2)
        self.assertAlmostEqual(got["january"], 0.8)

    def test_a_day_recorded_with_no_date_given_is_londons_today(self):
        f = self._forecast()
        f._record_model_day = MagicMock()
        f._morning_baselines = {}
        moment = datetime(2031, 7, 1, 0, 30, tzinfo=london_tz())
        with patch.object(openmeteo_forecast, "london_now", return_value=moment):
            f.record_accuracy(12.0)
        f._record_model_day.assert_called_once_with(12.0, "2031-07-01")


# ============================================================
# The export limit is read safely, export on or off
# ============================================================

class TestTheExportLimitIsReadSafely(unittest.TestCase):
    """The Flux sale and the VPP read the export limit whether export is on or off.

    The Configure dialog no longer checks the limit while its box is hidden
    (export off), so the readers must not trust it: a limit that is blank, not a
    number, not finite or outside 0.5 kW to 100 kW reads as 4 kW, the figure the
    dialog starts with, and that is said once.
    """

    BAD = ("", "four", "nan", "inf", "-inf", "0", "-3", "0.2", "500", True)

    def _plugin(self, prefs):
        p = TC._mk_plugin()
        p.pluginPrefs = dict({"exportEnabled": False}, **prefs)
        p._wear_p_per_kwh = lambda: 0.0
        p._flux_planner_floor_pct = lambda: 15.0
        return p

    def test_the_flux_sale_gets_4_kw_for_a_limit_it_cannot_use(self):
        for bad in self.BAD:
            with self.subTest(limit=bad), patch.object(plugin, "log"):
                site = self._plugin({"maxExportKw": bad})._flux_site()
                self.assertEqual(site.export_limit_w, 4000)

    def test_the_vpp_reserve_gets_4_kw_for_a_limit_it_cannot_use(self):
        for bad in self.BAD:
            with self.subTest(limit=bad), patch.object(plugin, "log"):
                p = self._plugin({"maxExportKw": bad})
                p.store["vpp_state"] = plugin.VPP_ANNOUNCED
                p.store["vpp_event"] = {"duration_hrs": 1.0}
                self.assertAlmostEqual(p._compute_vpp_reserved_kwh(),
                                       4.0 / plugin.VPP_DISCHARGE_EFFICIENCY)

    def test_a_good_limit_is_used_as_it_is_with_export_off_or_on(self):
        for on in (False, True):
            with self.subTest(export_on=on), patch.object(plugin, "log") as log:
                p = self._plugin({"maxExportKw": "3.68", "exportEnabled": on})
                self.assertEqual(p._flux_site().export_limit_w, 3680)
                self.assertEqual(_lines(log, "WARNING"), [])

    def test_a_limit_never_saved_is_4_kw_and_nothing_is_said(self):
        p = self._plugin({})
        with patch.object(plugin, "log") as log:
            self.assertEqual(p._flux_site().export_limit_w, 4000)
        self.assertEqual(_lines(log, "WARNING"), [])

    def test_the_fallback_is_said_once_in_plain_words(self):
        p = self._plugin({"maxExportKw": "nan"})
        with patch.object(plugin, "log") as log:
            for _ in range(5):
                p._flux_site()
                p._compute_vpp_reserved_kwh()
        said = [line for line in _lines(log, "WARNING") if "export limit" in line]
        self.assertEqual(len(said), 1, _lines(log))
        _is_plain(self, said[0])
        self.assertIn("4 kW", said[0])

    def test_it_is_said_again_if_the_limit_goes_bad_a_second_time(self):
        p = self._plugin({"maxExportKw": "nan"})
        with patch.object(plugin, "log") as log:
            p._flux_site()
            p.pluginPrefs["maxExportKw"] = "4.0"
            p._flux_site()
            p.pluginPrefs["maxExportKw"] = ""
            p._flux_site()
        self.assertEqual(len([s for s in _lines(log, "WARNING") if "export limit" in s]), 2)


# ============================================================
# Nothing the plugin says holds a character outside ASCII
# ============================================================

def _non_ascii_literals(source):
    """[(line, text)] for each string literal in `source` holding a non-ASCII
    character typed as itself. Comments and docstrings (and any other string
    that stands alone as a statement) are not literals the plugin can say.
    A character written as an escape, as the pound sign is, does not count."""
    import ast
    alone = {(n.value.lineno, n.value.col_offset) for n in ast.walk(ast.parse(source))
             if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
             and isinstance(n.value.value, str)}
    found = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.STRING:
            if tok.start in alone:
                continue
        elif tok.type != getattr(tokenize, "FSTRING_MIDDLE", None):
            continue
        if not tok.string.isascii():
            found.append((tok.start[0], tok.string))
    return found


class TestNoTextThePluginSaysIsOutsideAscii(unittest.TestCase):
    """Log lines, notifications and device states are ASCII (the pound sign by
    its escape). Indigo action scripts and the event log are not safe for
    anything else, and an em-dash typed into a sentence is how it gets there."""

    def test_the_scan_can_find_one(self):
        dash, pound = chr(0x2014), chr(0xA3)
        source = ("# a comment with " + dash + " in it\n"
                  "def f(x):\n"
                  "    \"\"\"A docstring with " + dash + " in it.\"\"\"\n"
                  "    a = 'plain'\n"
                  "    b = 'a dash " + dash + " here'\n"
                  "    c = f'cost " + pound + "{x}'\n"
                  "    d = 'cost \\u00a3 by its escape'\n"
                  "    return a, b, c, d\n")
        self.assertEqual([line for line, _text in _non_ascii_literals(source)], [5, 6])

    def test_no_string_literal_in_the_bundle_holds_one(self):
        names = sorted(n for n in os.listdir(BUNDLE) if n.endswith(".py"))
        self.assertGreater(len(names), 30)
        bad = []
        for name in names:
            with open(os.path.join(BUNDLE, name), encoding="utf-8") as fh:
                for line, text in _non_ascii_literals(fh.read()):
                    bad.append(f"{name}:{line}: {text[:60]!a}")
        self.assertEqual(bad, [], f"{len(bad)} string literals hold a non-ASCII character")


# ============================================================
# Finding 134 - every reader of the Flux price agrees
# ============================================================

class TestEveryReaderOfTheFluxPriceAgrees(unittest.TestCase):
    """134: one fixed Flux tariff, read four ways, gives one price.

    The planner's tariff, the tariff device, the web dashboard's status and the
    house cost ledger each ask for "the price in force now". On Flux that is the
    band the London clock is in. They share one helper today; this pins the
    agreement itself, so a fifth reader or a private copy of the rule shows up
    as a disagreement and not as a wrong bill.
    """

    FLUX = {"cheap_p": 17.1, "standard_p": 28.5, "peak_p": 39.9,
            "cheap_start": "02:00", "cheap_end": "05:00",
            "peak_start": "16:00", "peak_end": "19:00"}

    def _readings(self, when):
        p = TC._mk_plugin()
        p.data_dir = _tmpdirs.mkdtemp()
        info = {"tariff_key": plugin.TARIFF_FLUX, "display_name": "Octopus Flux"}
        p.latest_rates_data = {"tariff_info": info, plugin.TARIFF_FLUX: dict(self.FLUX)}
        dev = MagicMock()
        p._find_device = lambda which: dev if which == "tariffMonitor" else None
        with _ClockAt(when), patch.object(plugin, "log"), \
                patch.object(plugin, "indigo", MagicMock()):
            planner = p._build_tariff_data().today_rate_p
            p._update_tariff_device(info, p.latest_rates_data)
            states = {s["key"]: s["value"] for s in dev.updateStatesOnServer.call_args.args[0]}
            status = p.get_dashboard_data()["tariff"]["today_p"]
            ledger = p._house_cost_prices()[0]
        return {"the planner": planner, "the tariff device": float(states["rateToday"]),
                "the dashboard": status, "the cost ledger": ledger}

    def test_all_four_give_the_band_in_force(self):
        for label, when, price in (
                ("3am, the cheap band",        _london(2026, 12, 7, 3, 0),   17.1),
                ("noon, the day band",         _london(2026, 12, 7, 12, 0),  28.5),
                ("5pm, the peak",              _london(2026, 12, 7, 17, 0),  39.9),
                ("4:59am, still cheap",        _london(2026, 12, 7, 4, 59),  17.1),
                ("5am, the day band again",    _london(2026, 12, 7, 5, 0),   28.5),
                ("7pm, the peak is over",      _london(2026, 12, 7, 19, 0),  28.5),
                ("3am on a summer night",      _london(2026, 7, 7, 3, 0),    17.1),
                ("5pm on a summer afternoon",  _london(2026, 7, 7, 17, 0),   39.9)):
            with self.subTest(label):
                self.assertEqual(self._readings(when), dict.fromkeys(
                    ("the planner", "the tariff device", "the dashboard", "the cost ledger"),
                    price))

    def test_a_band_with_no_published_price_is_absent_for_all_four(self):
        # Never another band's price and never 0.
        flux = {k: v for k, v in self.FLUX.items() if k != "peak_p"}
        with patch.object(self, "FLUX", flux):
            p = TC._mk_plugin()
            p.data_dir = _tmpdirs.mkdtemp()
            info = {"tariff_key": plugin.TARIFF_FLUX, "display_name": "Octopus Flux"}
            p.latest_rates_data = {"tariff_info": info, plugin.TARIFF_FLUX: dict(flux)}
            dev = MagicMock()
            p._find_device = lambda which: dev if which == "tariffMonitor" else None
            with _ClockAt(_london(2026, 12, 7, 17, 0)), patch.object(plugin, "log"), \
                    patch.object(plugin, "indigo", MagicMock()):
                self.assertIsNone(p._build_tariff_data().today_rate_p)
                p._update_tariff_device(info, p.latest_rates_data)
                states = {s["key"]: s["value"]
                          for s in dev.updateStatesOnServer.call_args.args[0]}
                self.assertEqual(states["rateToday"], "")
                self.assertIsNone(p.get_dashboard_data()["tariff"]["today_p"])
                self.assertIsNone(p._house_cost_prices()[0])


# ============================================================
# Finding 135 - a whole tick after a restart in the middle of a window
# ============================================================

class _Inverter(FS._FakeModbus):
    """The supervisor suite's inverter, with registers that remember what was
    written to them, as the real one does across a restart of the plugin."""

    def __init__(self, soc):
        super().__init__(soc)
        self.regs = {"mode": 2, "charge_limit": 10000, "discharge_limit": 10000,
                     "charge_cutoff": 100.0, "discharge_cutoff": 1.0, "backup_soc": 20.0,
                     "enabled": True, "grid_import_limit": 10000}

    def read_all(self):
        self.reads += 1
        return dict(self.read_power_flows(), gridStatus="On-grid")

    def set_charge_limit(self, watts, quiet=False):
        self.regs["charge_limit"] = watts
        return super().set_charge_limit(watts, quiet)

    def set_discharge_limit(self, watts, verify=True):
        self.regs["discharge_limit"] = watts
        return super().set_discharge_limit(watts, verify)

    def set_charge_cutoff(self, pct, verify=True):
        self.regs["charge_cutoff"] = pct
        return super().set_charge_cutoff(pct, verify)

    def set_discharge_cutoff(self, pct):
        self.regs["discharge_cutoff"] = pct
        return super().set_discharge_cutoff(pct)

    def set_remote_ems_mode(self, mode, verify=True):
        self.regs["mode"] = mode
        return super().set_remote_ems_mode(mode, verify)

    def enable_remote_ems(self, verify=True):
        self.regs["enabled"] = True
        return super().enable_remote_ems(verify)

    def set_backup_soc(self, pct, quiet=False, verify=True):
        self.regs["backup_soc"] = pct
        return super().set_backup_soc(pct, quiet, verify)

    def set_grid_import_limit(self, watts):
        self.regs["grid_import_limit"] = watts
        return super().set_grid_import_limit(watts)

    def read_ems_mode(self):
        return self.regs["mode"]

    def read_charge_limit(self):
        return self.regs["charge_limit"]

    def read_discharge_limit(self):
        return self.regs["discharge_limit"]

    def read_charge_cutoff(self):
        return self.regs["charge_cutoff"]

    def read_discharge_cutoff(self):
        return self.regs["discharge_cutoff"]

    def read_remote_ems_enabled(self):
        return self.regs["enabled"]

    def read_backup_soc(self):
        return self.regs["backup_soc"]

    def read_grid_import_limit(self):
        return self.regs["grid_import_limit"]


class TestAWholeTickAfterARestartMidWindow(unittest.TestCase):
    """135: the plugin restarts with a Flux trade live, and the real tick runs.

    A plugin built by its own start-up, on the data folder (and so the claim
    journal) the last one left, facing the same inverter with the charge or the
    sale still set on it. The tick is the real one, and so is every stage that
    can write to the inverter: the poll, the Flux supervisor with the real
    executor, the carried-window watch, the overnight cut-off, the battery
    manager, the midnight task, the scheduled import, the VPP hand-back retry
    and the Happy Hour overrun check. The stages that only fetch or record are
    stood in for. Over the first two ticks the inverter must receive exactly
    what the Flux supervisor alone would send it (its reconcile, then the trade
    again) and nothing from any other stage.
    """

    # Every stage that can write to the inverter. The rest fetch or record.
    REAL = ("_poll_modbus", "_cold_warmup_tick", "_flux_supervisor_tick",
            "_vpp_watch_carried_window", "_stop_overnight_charge_at_cutoff",
            "_evaluate_manager", "_check_midnight", "_check_scheduled_import",
            "_retry_vpp_handback", "_check_happy_hour_overrun")

    def _clocks(self, when):
        """Both clocks at `when`: the plugin's, and the one the executor is given."""
        stack = contextlib.ExitStack()
        stack.enter_context(_ClockAt(when))
        real = plugin._FluxExecutor
        stack.enter_context(patch.object(
            plugin, "_FluxExecutor",
            lambda *a, **k: real(*a, clock=lambda: plugin.datetime.now(timezone.utc), **k)))
        for name in ("log", "vpp_log", "_ensure_plugin_log"):
            stack.enter_context(patch.object(plugin, name, MagicMock()))
        return stack

    def _start(self, when, soc, folder, inverter):
        """A plugin as its own start-up builds it, armed for Flux on a Flux day."""
        with patch.object(plugin.Plugin, "_get_data_dir", return_value=folder), \
                patch.object(plugin, "install_timestamp_filter", None), \
                patch.object(plugin.Plugin, "logger", MagicMock(), create=True), \
                patch.object(plugin.indigo.PluginBase, "variableUpdated",
                             lambda self, a, b: None, create=True), \
                self._clocks(when):
            p = plugin.Plugin("com.example.test", "Test", "0.0", {})
        seeded, _ = FS._FluxCase()._at((when.hour, when.minute), soc=soc)
        p.store.update(seeded.store)
        p.logger               = MagicMock()
        p.pluginVersion        = "0.0"
        p.pluginPrefs          = seeded.pluginPrefs
        p.data_dir             = folder
        p.modbus               = inverter
        p.flux_executor        = None
        p.latest_inverter_data = dict(seeded.latest_inverter_data)
        p.latest_forecast_data = seeded.latest_forecast_data
        p.latest_rates_data    = seeded.latest_rates_data
        p._find_device         = MagicMock(return_value=None)
        p._trigger_event       = MagicMock()
        return p

    def _restarted(self, hhmm, soc):
        """(plugin, inverter, moment) just after a restart with the trade live."""
        when     = datetime(2026, 9, 16, hhmm[0], hhmm[1], tzinfo=london_tz())
        folder   = _tmpdirs.mkdtemp()
        inverter = _Inverter(soc)
        before   = self._start(when, soc, folder, inverter)
        for k in range(3):
            moment = when + timedelta(seconds=10 * k)
            before.latest_inverter_data["_read_at"] = moment.timestamp() - 1
            with self._clocks(moment):
                before._flux_supervisor_tick()
        self.assertTrue(before.flux_executor.owns_control, before.store.get("flux_status"))
        self.assertTrue(os.path.exists(os.path.join(folder, "flux_claim.json")))
        after = when + timedelta(minutes=1)
        inverter.writes.clear()
        return self._start(after, soc, folder, inverter), inverter, after

    def _two_passes(self, p, inverter, after, whole_tick):
        sent = []
        for k in range(2):
            moment = after + timedelta(seconds=10 * k)
            with self._clocks(moment):
                if whole_tick:
                    p._tick(moment.timestamp())
                else:
                    p.latest_inverter_data["_read_at"] = moment.timestamp() - 1
                    p._flux_supervisor_tick()
            sent.append(list(inverter.writes))
            inverter.writes.clear()
        return sent

    def _whole_ticks(self, hhmm, soc):
        p, inverter, after = self._restarted(hhmm, soc)
        order = []
        for name in TK.TICK_ORDER:
            if name in self.REAL:
                def stage(*a, _name=name, _real=getattr(p, name), **k):
                    order.append(_name)
                    return _real(*a, **k)
            else:
                def stage(*a, _name=name, **k):
                    order.append(_name)
            setattr(p, name, stage)
        p._vpp_poll_interval        = MagicMock(return_value=60)
        p._saving_sessions_interval = MagicMock(return_value=3600)
        sent = self._two_passes(p, inverter, after, whole_tick=True)
        return p, inverter, sent, order

    def _check(self, hhmm, soc, mode, label):
        ref_p, ref_inverter, after = self._restarted(hhmm, soc)
        supervisor_alone = self._two_passes(ref_p, ref_inverter, after, whole_tick=False)
        # The reference is not empty: a reconcile, then the trade set again.
        self.assertTrue(supervisor_alone[0], label)
        self.assertIn(("mode", mode), supervisor_alone[1], label)

        p, inverter, sent, order = self._whole_ticks(hhmm, soc)
        self.assertEqual(sent, supervisor_alone,
                         f"{label}: a stage other than the Flux supervisor wrote to the inverter")
        self.assertTrue(p.flux_executor.owns_control, label)
        self.assertEqual(inverter.regs["mode"], mode, label)
        # No stage raised: the tick logs a stage fault through the plugin's logger.
        faults = [str(c) for c in p.logger.error.call_args_list + p.logger.exception.call_args_list]
        self.assertEqual(faults, [], label)
        # The real stage order, with the supervisor ahead of the battery manager.
        first = order[:order.index("_poll_modbus", 1)] if order.count("_poll_modbus") > 1 else order
        self.assertEqual(first, [n for n in TK.TICK_ORDER if n in first], label)
        for name in self.REAL:
            self.assertIn(name, first, f"{label}: {name} did not run on the first tick")
        self.assertLess(first.index("_flux_supervisor_tick"), first.index("_evaluate_manager"))
        self.assertIsNotNone(p.latest_decision, f"{label}: the battery manager did not decide")

    def test_a_restart_at_half_past_three_leaves_the_cheap_charge_to_flux(self):
        self._check((3, 29), 50.0, 3, "3:30am, charging")

    def test_a_restart_at_five_in_the_afternoon_leaves_the_peak_sale_to_flux(self):
        self._check((16, 59), 90.0, 5, "5pm, selling")


if __name__ == "__main__":
    unittest.main()
