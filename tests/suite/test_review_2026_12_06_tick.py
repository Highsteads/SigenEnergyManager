#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_review_2026_12_06_tick.py
# Description: Pins the main-loop, thread and persistence fixes from the 06-12-2026
#              deep review: each tick stage isolated (1, 25, 92, 136), the plugin's own
#              log file never fatal (13), start-up steps independent (14), one lock for
#              daily_history.json and the Flux rate store (2, 26, 61), the cost settle
#              stopping at a failed fetch (8), the midnight network calls outside the
#              state lock (10), the half-hourly record (9, 66, 68, 69), the midnight
#              append by date (67), the shutdown order (28, 104) and the Flux
#              supervisor's error and disabled paths (36, 37, 141). Then the four
#              points and the lesser ones from the independent audit of that batch.
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.1

import json
import os
import sys
import time
import _tmpdirs
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))

import test_plugin_daily_energy as DE      # noqa: E402,F401  (the repo's own plugin factory)
import test_device_lifecycle as DL         # noqa: E402  (its indigo stand-ins)
import test_flux_supervisor as FS          # noqa: E402  (its supervisor harness)
import plugin                              # noqa: E402
import economics                           # noqa: E402
import tick_stages                         # noqa: E402
from london_time import london_tz          # noqa: E402

NOW = 1_800_000_000.0


def _errors(logger, needle):
    """The logger.error lines that hold `needle`."""
    return [c.args[0] for c in logger.error.call_args_list if needle in str(c.args[0])]


class _RealPlugin(unittest.TestCase):
    """A real Plugin, built by its own __init__ on a scratch data folder."""

    def setUp(self):
        self.dd = _tmpdirs.mkdtemp()
        stack = [patch.object(plugin.Plugin, "_get_data_dir", return_value=self.dd),
                 patch.object(plugin, "install_timestamp_filter", None),
                 patch.object(plugin.Plugin, "logger", MagicMock(), create=True),
                 patch.object(plugin, "log", MagicMock()),
                 patch.object(plugin, "vpp_log", MagicMock()),
                 patch.object(plugin, "_ensure_plugin_log", MagicMock()),
                 patch.object(plugin.indigo.PluginBase, "variableUpdated",
                              lambda self, a, b: None, create=True)]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        self.p = plugin.Plugin("com.example.test", "Test", "0.0", {})
        self.p.pluginPrefs = {}


# ================================================================
# Findings 1, 25, 92, 136 - each stage of the tick runs by itself
# ================================================================

# Every stage method the tick calls, in the order the tick calls it.
TICK_ORDER = (
    "_poll_modbus", "_refresh_forecast", "_cold_warmup_tick", "_flux_supervisor_tick",
    "_vpp_watch_carried_window", "_stop_overnight_charge_at_cutoff", "_evaluate_manager",
    "_start_octopus_refresh", "_refresh_consumption_profile", "_settle_whole_house_costs",
    "_poll_vpp", "_save_accumulators", "_publish_house_cost", "_save_house_cost",
    "_check_midnight", "_check_scheduled_import", "_start_storm_watch",
    "_check_saving_sessions", "_check_free_hour_credits", "_log_halfhourly_to_db",
    "_write_energy_summary_variables", "_retry_vpp_handback", "_scan_axle_mail",
    "_poll_axle_account", "_check_ledger_freshness", "_check_happy_hour_overrun")

# The stages that give the inverter back or stop a forced mode. They run even
# when every stage before them raised.
SAFETY = ("_flux_supervisor_tick", "_stop_overnight_charge_at_cutoff",
          "_retry_vpp_handback", "_check_happy_hour_overrun")

# The stages that decide what the inverter does.
CONTROL = SAFETY + ("_evaluate_manager", "_check_scheduled_import", "_check_midnight")


class _TickBase(_RealPlugin):

    def setUp(self):
        super().setUp()
        p = self.p
        for name in TICK_ORDER:
            setattr(p, name, MagicMock(name=name))
        p._vpp_poll_interval        = MagicMock(return_value=60)
        p._saving_sessions_interval = MagicMock(return_value=3600)


class TestOneStageCannotStopTheOthers(_TickBase):

    def test_the_harness_runs_every_stage_on_a_first_tick(self):
        self.p._tick(NOW)
        for name in TICK_ORDER:
            with self.subTest(stage=name):
                getattr(self.p, name).assert_called_once()

    def test_a_stage_that_raises_leaves_every_later_stage_running(self):
        for i, bad in enumerate(TICK_ORDER):
            with self.subTest(raising=bad):
                self.setUp()
                p = self.p
                getattr(p, bad).side_effect = RuntimeError(f"{bad} broke")
                p._tick(NOW)                      # must not raise
                for later in TICK_ORDER[i + 1:]:
                    self.assertEqual(getattr(p, later).call_count, 1,
                                     f"{later} did not run after {bad} raised")
                for name in CONTROL:
                    self.assertEqual(getattr(p, name).call_count, 1,
                                     f"control stage {name} did not run when {bad} raised")

    def test_the_safety_stages_run_when_every_other_stage_raises(self):
        p = self.p
        for name in TICK_ORDER:
            if name not in SAFETY:
                getattr(p, name).side_effect = RuntimeError(f"{name} broke")
        p._tick(NOW)
        for name in SAFETY:
            getattr(p, name).assert_called_once()

    def test_a_failed_half_hourly_row_still_writes_the_variables_and_the_stamp(self):
        p = self.p
        p._log_halfhourly_to_db.side_effect = RuntimeError("disk full")
        p._tick(NOW)
        p._write_energy_summary_variables.assert_called_once()
        self.assertEqual(p.store["last_energy_var"], NOW)

    def test_stop_thread_from_any_stage_leaves_the_tick(self):
        for bad in TICK_ORDER:
            with self.subTest(raising=bad):
                self.setUp()
                p = self.p
                getattr(p, bad).side_effect = p.StopThread()
                with self.assertRaises(p.StopThread):
                    p._tick(NOW)
                self.assertEqual(_errors(p.logger, "[Tick]"), [])


class TestAFailingStageIsBackedOffAndLoggedSparingly(_TickBase):

    def test_the_traceback_is_logged_once_then_at_most_every_ten_minutes(self):
        p = self.p
        p._refresh_forecast.side_effect = RuntimeError("bad forecast")
        p._tick(NOW)
        first = _errors(p.logger, "solar forecast")
        self.assertEqual(len(first), 1)
        self.assertIsNotNone(p.logger.error.call_args.kwargs.get("exc_info"))
        for minute in range(1, 10):                       # nine more failures, one a minute
            p._tick(NOW + 60.0 * minute)
        self.assertEqual(p._refresh_forecast.call_count, 10)
        self.assertEqual(len(_errors(p.logger, "solar forecast")), 1)
        p._tick(NOW + 600.0)
        lines = _errors(p.logger, "solar forecast")
        self.assertEqual(len(lines), 2)
        self.assertIn("9 more times", lines[1])

    def test_a_failed_stage_waits_a_minute_and_not_its_whole_interval(self):
        p = self.p
        self.assertGreater(plugin.FORECAST_FETCH_INTERVAL, 60.0)
        p._refresh_forecast.side_effect = RuntimeError("bad forecast")
        p._tick(NOW)
        for later in (10.0, 30.0, 50.0):
            p._tick(NOW + later)
        self.assertEqual(p._refresh_forecast.call_count, 1)   # not on every tick
        p._tick(NOW + 60.0)
        self.assertEqual(p._refresh_forecast.call_count, 2)   # and not an hour later

    def test_a_stage_with_a_short_interval_keeps_its_own_interval(self):
        p = self.p
        self.assertLessEqual(plugin.MANAGER_EVAL_INTERVAL, 60.0)
        p._evaluate_manager.side_effect = RuntimeError("bad decision")
        p._tick(NOW)
        p._tick(NOW + plugin.MANAGER_EVAL_INTERVAL - 1.0)
        self.assertEqual(p._evaluate_manager.call_count, 1)
        p._tick(NOW + plugin.MANAGER_EVAL_INTERVAL)
        self.assertEqual(p._evaluate_manager.call_count, 2)

    def test_a_stamp_the_stage_pushed_into_the_future_is_kept(self):
        p = self.p

        def outage():
            p.store["last_modbus"] = NOW + 300.0          # the Modbus outage back-off
            raise RuntimeError("after the back-off")
        p._poll_modbus.side_effect = outage
        p._tick(NOW)
        self.assertEqual(p.store["last_modbus"], NOW + 300.0)

    def test_a_working_stage_is_not_touched(self):
        p = self.p
        p._tick(NOW)
        self.assertEqual(p.store["last_forecast"], NOW)
        self.assertEqual(p.store["last_manager"], NOW)
        self.assertEqual(p.logger.error.call_count, 0)


class TestTheLoopItself(_RealPlugin):

    def test_a_tick_that_raises_every_time_logs_one_traceback_and_stops_cleanly(self):
        p = self.p
        p._tick = MagicMock(side_effect=RuntimeError("outside every stage"))
        sleeps = []

        def sleep(_seconds):
            sleeps.append(1)
            if len(sleeps) >= 5:
                raise p.StopThread()
        p.sleep = sleep
        p.runConcurrentThread()                          # returns: StopThread is not an error
        self.assertEqual(p._tick.call_count, 5)
        self.assertEqual(len(_errors(p.logger, "[Tick]")), 1)
        self.assertEqual(p.logger.exception.call_count, 0)

    def test_stop_thread_from_the_tick_ends_the_loop(self):
        p = self.p
        p._tick = MagicMock(side_effect=p.StopThread())
        p.sleep = MagicMock()
        p.runConcurrentThread()
        p.sleep.assert_not_called()
        self.assertEqual(p.logger.error.call_count, 0)


# ================================================================
# Finding 13 - the plugin's own log file can never stop the plugin
# ================================================================

class TestThePluginLogFileIsNeverFatal(unittest.TestCase):

    def setUp(self):
        saved = (plugin._plugin_log_fh, plugin._plugin_log_date)

        def restore():
            fh = plugin._plugin_log_fh
            if fh is not None and fh is not saved[0]:
                fh.close()
            plugin._plugin_log_fh, plugin._plugin_log_date = saved
        self.addCleanup(restore)
        plugin._plugin_log_fh, plugin._plugin_log_date = None, None

    def test_a_logs_folder_that_cannot_be_made_does_not_raise(self):
        dd = _tmpdirs.mkdtemp()
        with open(os.path.join(dd, "logs"), "w", encoding="utf-8") as fh:
            fh.write("a file where the folder should be")
        # The whole stand-in is swapped, never one attribute of the shared stub:
        # patching a child of a MagicMock deletes it for every later test.
        with DL._indigo_with() as stub:
            plugin._ensure_plugin_log(dd)                 # must not raise
            plugin._ensure_plugin_log(dd)
        self.assertIsNone(plugin._plugin_log_fh)
        self.assertIsNone(plugin._plugin_log_date)        # so the next call tries again
        self.assertIn("could not be opened", stub.server.log.call_args.args[0])

    def test_a_good_folder_still_opens_the_file(self):
        dd = _tmpdirs.mkdtemp()
        plugin._ensure_plugin_log(dd)
        self.assertIsNotNone(plugin._plugin_log_fh)
        self.assertEqual(len(os.listdir(os.path.join(dd, "logs"))), 1)


# ================================================================
# Finding 14 - each start-up step fails by itself
# ================================================================

STARTUP_STEPS = ("_init_modules", "_init_timeseries_db", "_refresh_forecast",
                 "_rehydrate_vpp_state", "_forward_plan_restore",
                 "_write_site_config", "_log_bank_first_setting",
                 "_log_tariff_override_setting", "_log_saving_session_auto_join_setting",
                 "_check_for_update", "_ensure_pause_variable")

# What each step is called in the ERROR line.
STARTUP_NAMES = {"_init_modules": "module set-up",
                 "_init_timeseries_db": "half-hourly database",
                 "_refresh_forecast": "first solar forecast",
                 "_rehydrate_vpp_state": "Axle window resume",
                 "_forward_plan_restore": "last plan ahead",
                 "_write_site_config": "site_config.json",
                 "_log_bank_first_setting": "bank-first setting check",
                 "_log_tariff_override_setting": "tariff override check",
                 "_log_saving_session_auto_join_setting": "Saving Sessions setting check"}


class TestStartupStepsAreIndependent(_RealPlugin):

    def _start(self, raising=None, ensure=None):
        p = self.p
        for name in STARTUP_STEPS:
            setattr(p, name, MagicMock(name=name))
        if raising:
            getattr(p, raising).side_effect = RuntimeError(f"{raising} broke")
        p.forecast      = None
        p.pluginVersion = "0.0"
        p.pluginPrefs   = {"floodPrevTargetSoc": "40"}
        self.dash = MagicMock()
        with patch.object(plugin, "_ensure_plugin_log", ensure or MagicMock()), \
                patch.object(plugin, "WebDashboard", self.dash), \
                DL._indigo_with(devices=DL._Devices(), variables=DL._Vars()):
            p.startup()
        return p

    def test_a_step_that_raises_does_not_stop_the_steps_after_it(self):
        for bad, said in STARTUP_NAMES.items():
            with self.subTest(raising=bad):
                self.setUp()
                p = self._start(raising=bad)
                for name in STARTUP_STEPS:
                    getattr(p, name).assert_called_once()
                self.dash.return_value.start.assert_called_once()
                # The flood-prevention floor is rehydrated whatever failed.
                self.assertEqual(p.store["flood_prev_target_soc"], 40.0)
                self.assertTrue(p.store["raised_floor_unconfirmed"])
                lines = _errors(p.logger, "[Startup]")
                self.assertEqual(len(lines), 1)
                self.assertIn(f"'{said}'", lines[0])

    def test_a_log_file_that_cannot_be_opened_does_not_stop_the_start(self):
        p = self._start(ensure=MagicMock(side_effect=OSError("no folder")))
        p._init_modules.assert_called_once()
        self.assertIn("'plugin log file'", _errors(p.logger, "[Startup]")[0])

    def test_one_bad_device_does_not_stop_the_others(self):
        # Batch F (findings 18 and 23): startup() no longer seeds the devices at
        # all; Indigo's deviceStartComm call for each device does, and each call
        # has its own guard. So a device that cannot be seeded is still held to
        # itself, one call further out than when this test was written.
        p = self.p
        seen = []

        def initial(dev):
            seen.append(dev.id)
            if dev.id == 1:
                raise RuntimeError("bad device")
        p._set_device_initial_state = initial
        devs = DL._Devices({1: DL._dev("battery", 1), 2: DL._dev("inverter", 2)})
        with DL._indigo_with(devices=devs, variables=DL._Vars()):
            for dev in devs.values():
                p.deviceStartComm(dev)
        self.assertEqual(seen, [1, 2])
        self.assertEqual(len(_errors(p.logger, "deviceStartComm")), 1)

    def test_a_clean_start_logs_no_error(self):
        p = self._start()
        self.assertEqual(p.logger.error.call_count, 0)


class TestTheSharedSettingsFileIsAlwaysWritten(unittest.TestCase):
    """_write_site_config: a helper that raises, or a value json cannot write,
    must not raise out of it (it runs at start-up and on a settings save)."""

    def _plugin(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.pluginVersion     = "test"
        p.latest_rates_data = {}
        p._dawn_target_pct  = lambda: 15.0
        p.store["consumption_profile"] = [0.5] * 48
        return p

    def test_a_failed_uplift_or_profile_helper_still_writes_the_file(self):
        for helper in ("_measured_day_uplifts", "_day_profiles"):
            with self.subTest(helper=helper):
                p = self._plugin()
                setattr(p, helper, MagicMock(side_effect=RuntimeError("no data")))
                written = {}
                with patch.object(plugin, "_atomic_write_json",
                                  lambda path, data: written.update(data=data)):
                    p._write_site_config()                # must not raise
                self.assertEqual(len(written["data"]["consumption"]["hourly_kwh"]["monday"]), 24)
                p.logger.warning.assert_called_once()

    def test_a_value_json_cannot_write_is_a_warning_not_a_crash(self):
        p = self._plugin()
        with patch.object(plugin, "_atomic_write_json",
                          MagicMock(side_effect=TypeError("not serialisable"))):
            p._write_site_config()                        # must not raise
        self.assertIn("Cannot write", p.logger.warning.call_args.args[0])


# ================================================================
# Findings 28 and 104 - the stop and wake paths
# ================================================================

class TestShutdownClosesItsOwnLogLast(unittest.TestCase):

    def setUp(self):
        saved = (plugin._plugin_log_fh, plugin._plugin_log_date)

        def restore():
            plugin._plugin_log_fh, plugin._plugin_log_date = saved
        self.addCleanup(restore)
        self.fh = MagicMock(name="log file")
        plugin._plugin_log_fh = self.fh

    def _plugin(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.web_dashboard    = None
        p._flux_release    = lambda why: ""
        p._save_house_cost = MagicMock()
        return p

    def test_the_file_is_still_open_for_the_hand_back_and_the_final_save(self):
        p = self._plugin()
        seen = []
        p._hand_back_for_stop = lambda released: seen.append(
            ("hand-back", plugin._plugin_log_fh is self.fh, self.fh.close.called))
        p._save_accumulators = lambda: seen.append(
            ("save", plugin._plugin_log_fh is self.fh, self.fh.close.called))
        with patch.object(plugin, "log"):
            p.shutdown()
        # save first (local), then the device hand-back, then the last save:
        # the order of 5.139.1, each with the file still open.
        self.assertEqual(seen, [("save", True, False), ("hand-back", True, False),
                                ("save", True, False)])
        self.fh.close.assert_called_once()
        self.assertIsNone(plugin._plugin_log_fh)

    def test_the_file_is_closed_even_when_the_last_save_raises(self):
        p = self._plugin()
        p._hand_back_for_stop = MagicMock()
        calls = []

        def save():
            # Still open, and not yet closed, when each save runs. Without this
            # the test passed on the fault itself: a file closed BEFORE the
            # hand-back and the last save is also "closed once" at the end.
            calls.append((plugin._plugin_log_fh is self.fh, self.fh.close.called))
            if len(calls) == 2:
                raise OSError("disk full")
        p._save_accumulators = save
        with patch.object(plugin, "log"), self.assertRaises(OSError):
            p.shutdown()
        self.assertEqual(calls, [(True, False), (True, False)])
        self.fh.close.assert_called_once()
        self.assertIsNone(plugin._plugin_log_fh)


class TestWakeStopsADashboardStillHeld(unittest.TestCase):

    def test_an_old_dashboard_is_stopped_before_the_new_one_starts(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        order = []
        old = MagicMock(name="old dashboard")
        old.stop.side_effect = lambda: order.append("old stopped")
        p.web_dashboard = old
        p._resolve_dashboard_bind  = lambda: plugin.DASHBOARD_BIND_LOOPBACK
        p._resolve_dashboard_token = lambda: "t"
        made = MagicMock(name="WebDashboard")
        made.return_value.start.side_effect = lambda: order.append("new started")
        with patch.object(plugin, "log"), \
                patch.object(plugin.indigo.PluginBase, "wake_up", create=True), \
                patch.object(plugin, "WebDashboard", made):
            p.wake_up()
        self.assertEqual(order, ["old stopped", "new started"])
        self.assertIs(p.web_dashboard, made.return_value)

    def test_a_stop_that_raises_does_not_prevent_the_new_dashboard(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        old = MagicMock(name="old dashboard")
        old.stop.side_effect = RuntimeError("already gone")
        p.web_dashboard = old
        p._resolve_dashboard_bind  = lambda: plugin.DASHBOARD_BIND_LOOPBACK
        p._resolve_dashboard_token = lambda: "t"
        made = MagicMock(name="WebDashboard")
        with patch.object(plugin, "log") as logged, \
                patch.object(plugin.indigo.PluginBase, "wake_up", create=True), \
                patch.object(plugin, "WebDashboard", made):
            p.wake_up()
        # The stop was tried. Without this the test passed on code that never
        # stopped the old dashboard at all, where nothing could raise.
        old.stop.assert_called_once()
        made.return_value.start.assert_called_once()
        self.assertIs(p.web_dashboard, made.return_value)
        warned = [c.args[0] for c in logged.call_args_list
                  if c.kwargs.get("level") == "WARNING"]
        self.assertEqual(len(warned), 1)
        self.assertIn("already gone", warned[0])


# ================================================================
# Finding 36 - a fault of the supervisor's own is not a pre-emption
# ================================================================

class TestASupervisorFaultIsNotAPreemption(unittest.TestCase):

    def _plugin(self, owns=True, release_ok=True):
        ex = FS._FakeExecutor(owns=owns)
        ex.release_ok = release_ok
        p = FS._mk_plugin(FS._flux_prefs(), executor=ex)
        p._flux_baseline = MagicMock(return_value={})
        p._policy_discharge_floor_pct = lambda dispatch_event=None: 15.0
        p._flux_supervisor_step = MagicMock(side_effect=RuntimeError("boom"))
        p.store["flux_preempted_at"] = 0.0
        p.store["flux_clear_ticks"]  = 99
        return p, ex

    def test_no_stand_down_follows_a_fault(self):
        for owns in (True, False):
            with self.subTest(owns=owns):
                p, ex = self._plugin(owns=owns)
                with patch.object(plugin, "log"):
                    p._flux_supervisor_tick()
                p.logger.exception.assert_called_once()
                self.assertEqual(p.store["flux_preempted_at"], 0.0)
                self.assertEqual(p.store["flux_clear_ticks"], 99)
                # Audit of batch B: no five-minute stand-down, but a minute's
                # wait before the next claim (this asserted that Flux could
                # claim again on the very next tick, which let a fault after
                # the claim repeat every tick).
                self.assertFalse(p._flux_may_claim())
                later = time.time() + plugin.FLUX_FAULT_BACKOFF_S + 1
                with patch.object(plugin.time, "time", return_value=later):
                    self.assertTrue(p._flux_may_claim())      # not five minutes
                self.assertFalse(ex.owns_control)             # and nothing left forced

    def test_an_unconfirmed_hand_back_keeps_the_claim(self):
        p, ex = self._plugin(owns=True, release_ok=False)
        with patch.object(plugin, "log"):
            p._flux_supervisor_tick()
        self.assertTrue(ex.owns_control)
        self.assertFalse(any(c["supervisor_owns"] for c in ex.calls),
                         "the claim was given up as if another owner had taken over")
        self.assertEqual(p.store["flux_last_result"], "pending")
        self.assertEqual(p.store["flux_preempted_at"], 0.0)

    def test_a_real_pre_emption_still_stands_down_and_gives_the_claim_up(self):
        p, ex = self._plugin(owns=True, release_ok=False)
        with patch.object(plugin, "log"):
            self.assertTrue(p._flux_preempt("a manual import"))
        self.assertFalse(ex.owns_control)
        self.assertTrue(any(c["supervisor_owns"] for c in ex.calls))
        self.assertGreater(p.store["flux_preempted_at"], 0.0)
        self.assertEqual(p.store["flux_clear_ticks"], 0)
        self.assertFalse(p._flux_may_claim())


# ================================================================
# Findings 37 and 141 - the path taken while Flux is switched off
# ================================================================

class TestFluxSwitchedOff(unittest.TestCase):

    def _plugin(self, executor=None):
        p = FS._mk_plugin(FS._flux_prefs(fluxEnabled=False), executor=executor)
        p._flux_baseline = MagicMock(return_value={})
        return p

    def test_a_raise_on_the_switched_off_path_stays_inside_the_stage(self):
        for what in ("_flux_other_owner", "_flux_recover_while_disabled"):
            with self.subTest(raising=what):
                p = self._plugin(FS._FakeExecutor(owns=True))
                setattr(p, what, MagicMock(side_effect=RuntimeError("boom")))
                p._flux_supervisor_tick()                     # must not raise
                p.logger.exception.assert_called_once()

    def test_stop_thread_on_the_switched_off_path_still_propagates(self):
        p = self._plugin(FS._FakeExecutor(owns=True))
        p._flux_other_owner = MagicMock(side_effect=p.StopThread())
        with self.assertRaises(p.StopThread):
            p._flux_supervisor_tick()
        p.logger.exception.assert_not_called()

    def test_the_owner_branch_step_is_guarded(self):
        ex = MagicMock()
        ex.owns_control = True
        ex.step.side_effect = RuntimeError("journal write failed")
        p = self._plugin(ex)
        p.store["vpp_state"] = "active"
        p._flux_recover_while_disabled()                      # must not raise
        self.assertEqual(p.store["flux_last_result"], "pending")
        self.assertIn("owns the inverter", p.store["flux_status"])
        self.assertIs(p.flux_executor, ex)                    # kept for the next tick

    def test_stop_thread_from_the_owner_branch_step_propagates(self):
        ex = MagicMock()
        ex.owns_control = True
        p = self._plugin(ex)
        ex.step.side_effect = p.StopThread()
        p.store["vpp_state"] = "active"
        with self.assertRaises(p.StopThread):
            p._flux_recover_while_disabled()

    def test_a_manual_pre_emption_lapses_while_flux_is_off(self):
        ex = FS._FakeExecutor(owns=False)
        p  = self._plugin(ex)
        p.store["flux_manual_preempt"]    = "a manual import"
        p.store["flux_manual_preempt_at"] = time.time() - plugin.FLUX_PREEMPT_COOLDOWN_S - 1
        p._flux_supervisor_tick()
        self.assertEqual(p.store["flux_manual_preempt"], "")
        self.assertEqual(p.store["flux_status"], "off")
        self.assertIsNone(p.flux_executor)                    # reconciled and let go

    def test_a_fresh_manual_pre_emption_still_holds_flux_off(self):
        ex = FS._FakeExecutor(owns=False)
        p  = self._plugin(ex)
        p.store["flux_manual_preempt"]    = "a manual import"
        p.store["flux_manual_preempt_at"] = time.time() - 5
        p._flux_supervisor_tick()
        self.assertEqual(p.store["flux_manual_preempt"], "a manual import")
        self.assertIn("a manual import owns the inverter", p.store["flux_status"])
        self.assertIs(p.flux_executor, ex)


# ================================================================
# Findings 2 and 61 - one lock for daily_history.json, changes applied by date
# ================================================================

def _history_path(folder):
    return os.path.join(folder, "daily_history.json")


def _write_history(folder, rows):
    with open(_history_path(folder), "w", encoding="utf-8") as fh:
        json.dump(rows, fh)


def _read_history(folder):
    with open(_history_path(folder), encoding="utf-8") as fh:
        return json.load(fh)


def _append_day(folder, row):
    """What the midnight task does on the tick thread, between a worker's read of
    the file and its write."""
    rows = _read_history(folder)
    rows.append(row)
    _write_history(folder, rows)


NEW_DAY = {"date": "2026-12-05", "pv_kwh": 3.0, "grid_import_kwh": 20.0}


class _OrderCheckingLock:
    """Stands in for _state_lock and fails the test if it is ever taken while
    this thread holds the history lock (the one order that could deadlock)."""

    def __init__(self, case):
        self.case  = case
        self.taken = 0

    def __enter__(self):
        self.case.assertFalse(economics.DAILY_HISTORY_LOCK._is_owned(),
                              "_state_lock taken while holding the history lock")
        self.taken += 1
        return self

    def __exit__(self, *exc):
        return False

    def _is_owned(self):
        return False


class TestTheWorkerNeverLosesADayTheTickAppended(unittest.TestCase):

    def _plugin(self, rows):
        p = DE._mk(_tmpdirs.mkdtemp())
        _write_history(p.data_dir, rows)
        p._state_lock = _OrderCheckingLock(self)
        return p

    def test_re_pricing_keeps_a_day_appended_while_it_was_working(self):
        p = self._plugin([{"date": "2026-12-03", "grid_export_kwh": 4.0, "export_rate_p": 9.0,
                           "export_rate_basis": "provisional"}])

        def weigh(side, date_str, spans=None):
            if not any(r["date"] == NEW_DAY["date"] for r in _read_history(p.data_dir)):
                _append_day(p.data_dir, NEW_DAY)          # midnight, mid-calculation
            return 15.0, "weighted"
        p._banded_rate_for_day = weigh
        with patch.object(plugin, "log"):
            self.assertEqual(p._reprice_provisional_days(), 1)
        rows = _read_history(p.data_dir)
        self.assertEqual([r["date"] for r in rows], ["2026-12-03", "2026-12-05"])
        self.assertEqual(rows[0]["export_rate_p"], 15.0)
        self.assertEqual(rows[0]["export_rate_basis"], "weighted")
        self.assertEqual(rows[0]["export_rate_p_provisional"], 9.0)
        self.assertEqual(rows[1], NEW_DAY)

    def test_re_pricing_leaves_a_row_that_is_no_longer_provisional(self):
        p = self._plugin([{"date": "2026-12-03", "export_rate_p": 9.0,
                           "export_rate_basis": "provisional"}])

        def weigh(side, date_str, spans=None):
            _write_history(p.data_dir, [{"date": "2026-12-03", "export_rate_p": 12.5,
                                         "export_rate_basis": "weighted"}])
            return 15.0, "weighted"
        p._banded_rate_for_day = weigh
        with patch.object(plugin, "log"):
            self.assertEqual(p._reprice_provisional_days(), 0)
        self.assertEqual(_read_history(p.data_dir)[0]["export_rate_p"], 12.5)

    def test_the_grid_only_backfill_keeps_a_day_appended_while_it_was_asking(self):
        p = self._plugin([{"date": "2026-12-03", "home_kwh": 20.0}])

        def weigh(side, date_str, spans=None):
            if date_str == "2026-12-03":
                _append_day(p.data_dir, dict(NEW_DAY, grid_only_rate_p=21.0))
            return 24.4, "weighted"
        p._banded_rate_for_day = weigh
        with patch.object(plugin, "log"):
            self.assertEqual(p._backfill_grid_only_rates(), 1)
        rows = _read_history(p.data_dir)
        self.assertEqual([r["date"] for r in rows], ["2026-12-03", "2026-12-05"])
        self.assertEqual(rows[0]["grid_only_rate_p"], 24.4)
        self.assertEqual(rows[0]["grid_only_rate_basis"], "weighted")
        self.assertEqual(rows[1]["grid_only_rate_p"], 21.0)

    def test_a_write_that_fails_is_still_a_warning_and_a_zero(self):
        p = self._plugin([{"date": "2026-12-03", "home_kwh": 20.0}])
        p._banded_rate_for_day = lambda side, date_str, spans=None: (24.4, "weighted")
        with patch.object(plugin, "log") as logged, \
                patch.object(plugin, "_atomic_write_json", side_effect=OSError("disk full")):
            self.assertEqual(p._backfill_grid_only_rates(), 0)
        self.assertIn("Could not save the grid-only rates", logged.call_args.args[0])
        self.assertFalse(economics.DAILY_HISTORY_LOCK._is_owned())


class TestTheMidnightAppendHoldsTheHistoryLock(unittest.TestCase):

    def test_the_file_is_written_with_the_lock_held(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        _write_history(p.data_dir, [{"date": "2026-12-03"}])
        held = []
        real = plugin._atomic_write_json

        def write(path, data):
            held.append(economics.DAILY_HISTORY_LOCK._is_owned())
            real(path, data)
        with patch.object(plugin, "log"), patch.object(plugin, "_atomic_write_json", write):
            p._write_daily_history("2026-12-04")
        self.assertEqual(held, [True])
        self.assertFalse(economics.DAILY_HISTORY_LOCK._is_owned())
        self.assertEqual([r["date"] for r in _read_history(p.data_dir)],
                         ["2026-12-03", "2026-12-04"])


# ================================================================
# Finding 67 - one history record a day
# ================================================================

class TestTheMidnightAppendIsByDate(unittest.TestCase):

    def test_a_second_run_for_the_same_day_adds_no_second_record(self):
        p = DE._mk(_tmpdirs.mkdtemp(), store={"pv_daily_kwh": 30.0})
        with patch.object(plugin, "log") as logged:
            p._write_daily_history("2026-12-04")
            first = _read_history(p.data_dir)
            self.assertEqual(len(first), 1)
            # The cost settle has since frozen the row; a restart then runs the
            # midnight task for the same day again, from restored totals.
            first[0]["cost_settled"] = True
            _write_history(p.data_dir, first)
            p.store["pv_daily_kwh"] = 28.5
            p._write_daily_history("2026-12-04")
        rows = _read_history(p.data_dir)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["cost_settled"])               # the first record, kept whole
        self.assertEqual(rows[0]["pv_kwh"], first[0]["pv_kwh"])
        self.assertIn("already holds a record for 2026-12-04", logged.call_args.args[0])

    def test_the_daily_counters_are_still_reset_on_the_second_run(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        with patch.object(plugin, "log"):
            p._write_daily_history("2026-12-04")
            p.store["export_count_today"] = 3
            p._write_daily_history("2026-12-04")
        self.assertEqual(p.store["export_count_today"], 0)

    def test_the_next_day_is_appended_as_before(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        with patch.object(plugin, "log"):
            p._write_daily_history("2026-12-04")
            p._write_daily_history("2026-12-05")
        self.assertEqual([r["date"] for r in _read_history(p.data_dir)],
                         ["2026-12-04", "2026-12-05"])


# ================================================================
# Finding 8 - the cost settle stops at a failed fetch and asks about two days
# ================================================================

SETTLE_NOW = datetime(2026, 12, 6, 12, 0, tzinfo=london_tz())


def _settle_day(offset):
    return (SETTLE_NOW - timedelta(days=offset)).strftime("%Y-%m-%d")


def _settle_row(offset, **extra):
    row = {"date": _settle_day(offset), "grid_import_kwh": 25.0, "grid_export_kwh": 3.0,
           "rate_today_p": 24.4, "export_rate_p": 15.0, "elec_standing_p_day": 61.5,
           "gas_unit_p_day": 6.0, "gas_standing_p_day": 30.0}
    row.update(extra)
    return row


class _Octo:
    """An Octopus client that answers from a table and counts what it was asked."""

    gas_mprn   = "1"
    gas_serial = "2"

    def __init__(self, failing=(), not_ready=(), on_import=None):
        self.failing   = set(failing)
        self.not_ready = set(not_ready)
        self.on_import = on_import
        self.asked     = []

    def get_account_financials(self, force=False):
        return {"elec": {"standing_p": 61.5, "unit_p": 24.4},
                "gas": {"standing_p": 30.0, "unit_p": 6.0}, "export": {"unit_p": 15.0}}

    def get_import_kwh_for_date(self, date_str):
        self.asked.append(("import", date_str))
        if self.on_import:
            self.on_import(date_str)
        if date_str in self.failing:
            return None
        if date_str in self.not_ready:
            return {"kwh": None, "slots": 0, "complete": False}
        return {"kwh": 10.0, "slots": 48, "complete": True}

    def get_gas_kwh_for_date(self, date_str):
        self.asked.append(("gas", date_str))
        if date_str in self.failing:
            return None
        return {"kwh": 50.0, "slots": 48, "complete": True, "m3": 4.5}


class TestTheCostSettleCannotHoldTheTick(unittest.TestCase):

    def _econ(self, rows, **octo):
        folder = _tmpdirs.mkdtemp()
        _write_history(folder, rows)
        o = _Octo(**octo)
        return economics.Economics(folder, octopus=o, now_fn=lambda: SETTLE_NOW), o, folder

    def test_a_failed_fetch_ends_the_cycle(self):
        E, o, folder = self._econ([_settle_row(n) for n in range(1, 8)],
                                  failing={_settle_day(n) for n in range(1, 8)})
        E._settle_whole_house_costs()
        self.assertEqual(o.asked, [("import", _settle_day(1))])     # one request, not fourteen
        self.assertFalse(any(r.get("cost_settled") for r in _read_history(folder)))

    def test_a_fetch_that_raises_ends_the_cycle_too(self):
        def boom(date_str):
            raise RuntimeError("timeout")
        E, o, folder = self._econ([_settle_row(n) for n in range(1, 8)], on_import=boom)
        E._settle_whole_house_costs()
        self.assertEqual(len(o.asked), 1)

    def test_at_most_two_days_are_asked_about_in_a_cycle(self):
        self.assertEqual(economics.Economics.COST_SETTLE_MAX_DAYS_PER_CYCLE, 2)
        E, o, folder = self._econ([_settle_row(n) for n in range(1, 8)])
        E._settle_whole_house_costs()
        self.assertEqual([d for kind, d in o.asked if kind == "import"],
                         [_settle_day(1), _settle_day(2)])           # newest first
        self.assertEqual(len(o.asked), 4)
        settled = [r["date"] for r in _read_history(folder) if r.get("cost_settled")]
        self.assertEqual(sorted(settled), sorted([_settle_day(1), _settle_day(2)]))

    def test_days_not_ready_do_not_starve_the_older_ones(self):
        """The newest day or two are always unsettled. Without turn-taking the cap
        would be spent on them every cycle and an older day would wait for ever."""
        E, o, folder = self._econ([_settle_row(n) for n in range(1, 6)],
                                  not_ready={_settle_day(1), _settle_day(2)})
        for _cycle in range(3):
            E._settle_whole_house_costs()
        settled = sorted(r["date"] for r in _read_history(folder) if r.get("cost_settled"))
        self.assertEqual(settled, sorted(_settle_day(n) for n in (3, 4, 5)))

    def test_a_failed_day_goes_first_next_time(self):
        E, o, folder = self._econ([_settle_row(n) for n in range(1, 4)],
                                  failing={_settle_day(1)})
        E._settle_whole_house_costs()
        o.failing.clear()
        o.asked.clear()
        E._settle_whole_house_costs()
        self.assertEqual(o.asked[0], ("import", _settle_day(1)))

    def test_a_house_with_no_gas_meter_is_not_asked_about_gas(self):
        E, o, folder = self._econ([_settle_row(1)])
        o.gas_mprn = ""
        E._settle_whole_house_costs()
        self.assertEqual(o.asked, [("import", _settle_day(1))])
        self.assertTrue(_read_history(folder)[0]["cost_settled"])

    def test_the_money_is_what_it_was(self):
        E, o, folder = self._econ([_settle_row(1)])
        E._settle_whole_house_costs()
        row = _read_history(folder)[0]
        self.assertEqual(row["elec_unit_cost_gbp"], 2.44)            # 10 kWh at 24.4p
        self.assertEqual(row["gas_unit_cost_gbp"], 3.0)              # 50 kWh at 6p
        self.assertEqual(row["whole_house_bill_gbp"], round(2.44 + 0.615 + 3.0 + 0.30, 2))
        self.assertEqual(row["export_revenue_gbp"], 0.45)
        self.assertEqual(row["gas_m3"], 4.5)

    def test_a_day_appended_during_the_fetch_is_kept_and_the_fresh_row_is_settled(self):
        folder_box = {}

        added = {"date": _settle_day(0), "pv_kwh": 3.0}

        def midnight(date_str):
            rows = _read_history(folder_box["f"])
            if len(rows) == 1:
                rows[0]["rate_today_p"] = 30.0                       # re-priced meanwhile
                rows.append(added)
                _write_history(folder_box["f"], rows)
        E, o, folder = self._econ([_settle_row(1)], on_import=midnight)
        folder_box["f"] = folder
        E._settle_whole_house_costs()
        rows = _read_history(folder)
        self.assertEqual([r["date"] for r in rows], [_settle_day(1), _settle_day(0)])
        self.assertEqual(rows[1], added)
        self.assertTrue(rows[0]["cost_settled"])
        self.assertEqual(rows[0]["elec_unit_cost_gbp"], 3.0)         # 10 kWh at the fresh 30p

    def test_no_request_is_made_with_the_history_lock_held(self):
        held = []
        E, o, folder = self._econ(
            [_settle_row(1)],
            on_import=lambda d: held.append(economics.DAILY_HISTORY_LOCK._is_owned()))
        E._settle_whole_house_costs()
        self.assertEqual(held, [False])


# ================================================================
# Finding 10 - the midnight task's network reads are outside the state lock
# ================================================================

class TestMidnightAsksOctopusWithTheLockFree(unittest.TestCase):

    D1, D2 = DE.D1, DE.D2

    def _plugin(self, octopus):
        p = DE._mk(_tmpdirs.mkdtemp(), store={"pv_daily_kwh": 9.0})
        del p.daily_energy
        del p._log_export_sync_summary                       # the real one
        p.octopus       = octopus
        p.export_mpan   = "1"
        p.export_serial = "2"
        p._log_halfhourly_to_db = MagicMock()
        return p

    def _run(self, p):
        with patch.object(plugin, "_local_today_str", return_value=self.D2), \
                patch.object(plugin, "log"), patch.object(plugin, "vpp_log"):
            return p._check_midnight()

    def test_every_octopus_call_is_made_without_the_state_lock(self):
        held = []
        octo = MagicMock()
        octo.api_key = "k"

        def financials(*a, **k):
            held.append(("financials", p._state_lock._is_owned()))
            return {"elec": {"standing_p": 61.5, "unit_p": 24.4}}

        def export(*a, **k):
            held.append(("export", p._state_lock._is_owned()))
            return {"kwh": 5.0, "slots": 48}
        octo.get_account_financials.side_effect = financials
        octo.get_export_kwh_for_date.side_effect = export
        p = self._plugin(octo)
        self.assertTrue(self._run(p))
        self.assertEqual(p.store["today_date"], self.D2)
        self.assertEqual([k for k, _ in held].count("financials"), 1)
        self.assertEqual([k for k, _ in held].count("export"), p.EXPORT_SYNC_WINDOW_DAYS)
        self.assertEqual([h for _, h in held if h], [], f"asked under the lock: {held}")
        # The rates read before the lock still reach the day's record.
        self.assertEqual(_read_history(p.data_dir)[-1]["elec_standing_p_day"], 61.5)
        self.assertIn("data", p.store["export_sync_cache"])

    def test_the_rollover_completes_when_every_fetch_fails(self):
        octo = MagicMock()
        octo.api_key = "k"
        octo.get_account_financials.side_effect = RuntimeError("Kraken down")
        octo.get_export_kwh_for_date.side_effect = RuntimeError("Octopus down")
        p = self._plugin(octo)
        self.assertTrue(self._run(p))
        self.assertEqual(p.store["today_date"], self.D2)
        row = _read_history(p.data_dir)[-1]
        self.assertEqual(row["date"], self.D1)
        self.assertEqual(row["pv_kwh"], 9.0)
        self.assertIsNone(row["elec_standing_p_day"])
        p._save_accumulators.assert_called()

    def test_nothing_is_asked_before_midnight(self):
        octo = MagicMock()
        p = self._plugin(octo)
        with patch.object(plugin, "_local_today_str", return_value=self.D1), \
                patch.object(plugin, "log"):
            self.assertFalse(p._check_midnight())
        octo.get_account_financials.assert_not_called()
        octo.get_export_kwh_for_date.assert_not_called()

    def test_a_direct_call_still_does_its_own_reads(self):
        octo = MagicMock()
        octo.api_key = "k"
        octo.get_account_financials.return_value = {"elec": {"standing_p": 61.5}}
        octo.get_export_kwh_for_date.return_value = {"kwh": 5.0, "slots": 48}
        p = self._plugin(octo)
        with patch.object(plugin, "_local_today_str", return_value=self.D2), \
                patch.object(plugin, "log"), patch.object(plugin, "vpp_log"):
            p._check_midnight_impl()
        octo.get_account_financials.assert_called_once()
        self.assertEqual(octo.get_export_kwh_for_date.call_count, p.EXPORT_SYNC_WINDOW_DAYS)


# ================================================================
# Finding 26 - the Flux rate store is written under the state lock
# ================================================================

class _CountingLock:
    """Wraps a real lock and counts each time it is taken from free, so a test
    can tell one hold of the lock from several."""

    def __init__(self, inner):
        self.inner = inner
        self.depth = 0
        self.holds = 0

    def __enter__(self):
        self.inner.acquire()
        if self.depth == 0:
            self.holds += 1
        self.depth += 1
        return self

    def __exit__(self, *exc):
        self.depth -= 1
        self.inner.release()
        return False

    def _is_owned(self):
        return self.inner._is_owned()


class _WatchedStore(dict):
    """A store that notes, for each Flux rate key written, whether the state
    lock was held by the writer."""

    KEYS = ("flux_account_evidence", "flux_import_slots", "flux_export_slots",
            "flux_rates_at", "flux_rates_problem")

    def __init__(self, plug, *a, **k):
        super().__init__(*a, **k)
        self.plug   = plug
        self.writes = []

    def __setitem__(self, key, value):
        if key in self.KEYS:
            self.writes.append((key, self.plug._state_lock._is_owned()))
        super().__setitem__(key, value)


class TestTheFluxRateStoreIsWrittenUnderTheLock(unittest.TestCase):

    def _plugin(self, evidence, schedule=None):
        p = FS._mk_plugin()
        p.store = _WatchedStore(p, p.store)
        p.octopus = MagicMock()
        p.octopus.get_account_agreements.return_value = evidence
        p.octopus._fetch_rate_schedule.side_effect = schedule or (lambda *a, **k: [
            {"valid_from": "2026-09-16T01:00:00Z", "valid_to": "2026-09-16T04:00:00Z",
             "value_inc_vat": 16.8}])
        p._reprice_provisional_days = MagicMock()
        p._backfill_grid_only_rates = MagicMock()
        return p

    def _unlocked(self, p):
        return [key for key, held in p.store.writes if not held]

    def test_a_good_refresh_writes_every_key_under_the_lock(self):
        p = self._plugin(FS._evidence())
        p._refresh_flux_rates()
        self.assertEqual({k for k, _ in p.store.writes}, set(_WatchedStore.KEYS))
        self.assertEqual(self._unlocked(p), [])
        self.assertEqual(p.store["flux_rates_problem"], "")

    def test_no_fetch_is_made_with_the_lock_held(self):
        held = []
        p = self._plugin(FS._evidence())

        def schedule(*a, **k):
            held.append(p._state_lock._is_owned())
            return [{"valid_from": "2026-09-16T01:00:00Z", "valid_to": "2026-09-16T04:00:00Z",
                     "value_inc_vat": 16.8}]
        p.octopus._fetch_rate_schedule.side_effect = schedule
        p._refresh_flux_rates()
        self.assertEqual(len(held), 6)
        self.assertFalse(any(held))

    def test_the_two_schedules_and_the_stamp_change_together(self):
        """A reader holding the lock sees the old pair or the new pair."""
        p = self._plugin(FS._evidence())
        p.store["flux_import_slots"] = ["old import"]
        p.store["flux_export_slots"] = ["old export"]
        p.store.writes.clear()
        lock = _CountingLock(p._state_lock)
        p._state_lock = lock
        holds = []
        real_set = p.store.__class__.__setitem__

        def note(store, key, value):
            if key in _WatchedStore.KEYS:
                holds.append((key, lock.holds, lock.depth > 0))
            real_set(store, key, value)
        with patch.object(_WatchedStore, "__setitem__", note):
            p._refresh_flux_rates()
        i = [k for k, _, _ in holds].index("flux_import_slots")
        four = holds[i:i + 4]
        self.assertEqual([k for k, _, _ in four],
                         ["flux_import_slots", "flux_export_slots",
                          "flux_rates_at", "flux_rates_problem"])
        # One hold of the lock for all four. The order alone said nothing: four
        # writes each under a lock of its own are in the same order, and a
        # reader can still get in between them.
        self.assertTrue(all(held for _, _, held in four))
        self.assertEqual(len({hold for _, hold, _ in four}), 1,
                         f"the lock was let go between the writes: {four}")

    def test_every_failure_path_writes_its_problem_under_the_lock(self):
        no_export = FS._evidence()
        no_export["export"] = {}

        def boom(*a, **k):
            raise RuntimeError("no network")
        for name, evidence, schedule in (
                ("failed account read", {}, None),
                ("no export agreement", no_export, None),
                ("a failed day", FS._evidence(), lambda *a, **k: None),
                ("empty schedules", FS._evidence(), lambda *a, **k: []),
                ("an exception", FS._evidence(), boom)):
            with self.subTest(path=name):
                p = self._plugin(evidence, schedule)
                with patch.object(plugin, "log"):
                    p._refresh_flux_rates()
                self.assertTrue(p.store["flux_rates_problem"])
                self.assertIn("flux_rates_problem", [k for k, _ in p.store.writes])
                self.assertEqual(self._unlocked(p), [])



# ================================================================
# Findings 9, 66, 68, 69 - the half-hourly record
# ================================================================

HH_KEYS  = ("hh_anchor_lifetime", "hh_anchor_soc_pct", "hh_anchor_at")
HH_SNAP0 = {"pv": 10.0, "gridImport": 5.0, "gridExport": 2.0, "home": 20.0}
HH_SNAP1 = dict(HH_SNAP0, home=20.9)             # 0.9 kWh used since the anchor


def _ago(**delta):
    # The recorder labels its rows by the London clock (review 06-12-2026), so
    # the anchors are written the same way: the host's own clock made these
    # tests fail on a machine set to any other zone.
    return (plugin._london_wall_clock() - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%S")


def _hh_plugin(folder, anchor_at, soc=50.0, table=True):
    """A plugin whose half-hourly anchors were taken at `anchor_at`, with 0.9 kWh
    of house use since, and a real halfhourly table in a scratch database."""
    p = DE._mk(folder)
    p.latest_inverter_data = {} if soc is None else {"batterySoc": soc}
    p._find_device = lambda *_a, **_k: None
    p.daily_energy = MagicMock()
    p.daily_energy.lifetime_snapshot.return_value = dict(HH_SNAP1)
    p.store.update({"hh_anchor_lifetime": dict(HH_SNAP0), "hh_anchor_soc_pct": 50.0,
                    "hh_anchor_at": anchor_at})
    if table:
        with patch.object(plugin, "log", MagicMock()):
            p._init_timeseries_db()
    else:
        open(os.path.join(folder, "energy_timeseries.db"), "a").close()   # a database with no table
    return p


def _hh_rows(folder):
    import sqlite3
    con = sqlite3.connect(os.path.join(folder, "energy_timeseries.db"))
    try:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute("SELECT * FROM halfhourly ORDER BY id")]
    finally:
        con.close()


def _hh_anchors(p):
    return {k: (dict(p.store[k]) if isinstance(p.store.get(k), dict) else p.store.get(k))
            for k in HH_KEYS}


def _warnings(log):
    return [str(c.args[0]) for c in log.call_args_list if c.kwargs.get("level") == "WARNING"]


class _HH(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmpdirs.mkdtemp()
        patcher = patch.object(plugin, "log", MagicMock())
        self.log = patcher.start()
        self.addCleanup(patcher.stop)


class TestAFailedWriteKeepsItsEnergyForTheNextRow(_HH):
    """Finding 66."""

    def test_the_anchors_stay_put_when_the_row_could_not_be_written(self):
        p = _hh_plugin(self.tmp, _ago(minutes=30), table=False)      # no table: the INSERT fails
        before = _hh_anchors(p)
        p._log_halfhourly_to_db_impl()
        self.assertEqual(_hh_anchors(p), before)
        self.assertTrue([c for c in self.log.call_args_list
                         if c.kwargs.get("level") == "ERROR" and "Write failed" in str(c.args[0])])

    def test_the_next_row_carries_both_periods(self):
        anchor = _ago(minutes=30)
        p = _hh_plugin(self.tmp, anchor, table=False)
        p._log_halfhourly_to_db_impl()                               # fails
        p._init_timeseries_db()                                      # the database is back
        p.daily_energy.lifetime_snapshot.return_value = dict(HH_SNAP1, home=21.5)
        p._log_halfhourly_to_db_impl()
        rows = _hh_rows(self.tmp)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["slot_start"], anchor)
        self.assertAlmostEqual(rows[0]["home_kwh"], 1.5)             # 0.9 + 0.6, nothing lost

    def test_a_row_that_was_written_still_moves_the_anchors(self):
        p = _hh_plugin(self.tmp, _ago(minutes=30))
        p._log_halfhourly_to_db_impl()
        rows = _hh_rows(self.tmp)
        self.assertEqual(len(rows), 1)
        self.assertEqual(p.store["hh_anchor_lifetime"], HH_SNAP1)
        self.assertEqual(p.store["hh_anchor_at"], rows[0]["slot_end"])


class TestNoRowIsBuiltOnAMissingBatteryReading(_HH):
    """Finding 68."""

    def test_the_first_anchor_is_not_seeded_from_a_reading_that_never_came(self):
        p = _hh_plugin(self.tmp, None, soc=None)
        for k in HH_KEYS:
            p.store[k] = None
        p._log_halfhourly_to_db_impl()
        self.assertEqual(_hh_anchors(p), dict.fromkeys(HH_KEYS))
        self.assertEqual(_hh_rows(self.tmp), [])

    def test_no_row_and_no_anchor_change_without_a_battery_reading(self):
        for bad in ({}, {"batterySoc": None}, {"batterySoc": "n/a"}):
            with self.subTest(reading=bad):
                p = _hh_plugin(self.tmp, _ago(minutes=30))
                p.latest_inverter_data = bad
                before = _hh_anchors(p)
                p._log_halfhourly_to_db_impl()               # must not raise
                self.assertEqual(_hh_anchors(p), before)
                self.assertEqual(_hh_rows(self.tmp), [])

    def test_a_real_nought_percent_is_still_a_reading(self):
        p = _hh_plugin(self.tmp, _ago(minutes=30), soc=0.0)
        p._log_halfhourly_to_db_impl()
        self.assertEqual(len(_hh_rows(self.tmp)), 1)


class TestALongGapIsNotShownAsOneHalfHour(_HH):
    """Finding 69."""

    def test_no_row_is_written_and_the_record_starts_again_from_now(self):
        p = _hh_plugin(self.tmp, _ago(hours=5))
        p._log_halfhourly_to_db_impl()
        self.assertEqual(_hh_rows(self.tmp), [])
        self.assertEqual(p.store["hh_anchor_lifetime"], HH_SNAP1)
        gap = plugin._london_wall_clock() - datetime.fromisoformat(p.store["hh_anchor_at"])
        self.assertLess(gap, timedelta(seconds=5))

    def test_one_warning_names_the_gap_and_the_energy_left_out(self):
        p = _hh_plugin(self.tmp, _ago(hours=5, minutes=2))
        p._log_halfhourly_to_db_impl()
        warned = _warnings(self.log)
        self.assertEqual(len(warned), 1, warned)
        self.assertIn("5 hours 2 minutes", warned[0])
        self.assertIn("0.9 kWh", warned[0])
        self.assertTrue(warned[0].isascii())

    def test_the_row_after_the_gap_is_an_ordinary_one(self):
        p = _hh_plugin(self.tmp, _ago(hours=5))
        p._log_halfhourly_to_db_impl()
        p.store["hh_anchor_at"] = _ago(minutes=30)       # half an hour passes
        p.daily_energy.lifetime_snapshot.return_value = dict(HH_SNAP1, home=21.1)
        p._log_halfhourly_to_db_impl()
        rows = _hh_rows(self.tmp)
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["home_kwh"], 0.2)

    def test_a_gap_of_under_three_hours_is_still_one_row_from_its_anchor(self):
        anchor = _ago(hours=2, minutes=50)
        p = _hh_plugin(self.tmp, anchor)
        p._log_halfhourly_to_db_impl()
        rows = _hh_rows(self.tmp)
        self.assertEqual([r["slot_start"] for r in rows], [anchor])
        self.assertEqual(_warnings(self.log), [])


class TestTheHalfHourlyAnchorsSurviveARestart(_RealPlugin):
    """Finding 9: the three anchors go to accumulators.json and come back."""

    def _saved(self, at=None):
        p = self.p
        p.data_dir = self.dd
        p.store.update({"hh_anchor_lifetime": dict(HH_SNAP0, batteryCharge=7.0),
                        "hh_anchor_soc_pct": 61.5,
                        "hh_anchor_at": at or _ago(minutes=12)})
        want = _hh_anchors(p)
        p._save_accumulators()
        return want

    def _restart(self):
        for k in HH_KEYS:
            self.p.store[k] = None
        self.p.store.pop("hh_anchor_restored", None)
        self.p._load_accumulators()

    def _tamper(self, change):
        path = os.path.join(self.dd, "accumulators.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        change(data)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def test_the_anchors_are_saved_and_come_back(self):
        want = self._saved()
        self._restart()
        self.assertEqual(_hh_anchors(self.p), want)
        self.assertTrue(self.p.store.get("hh_anchor_restored"))

    def test_they_come_back_whatever_day_the_file_was_saved_on(self):
        want = self._saved()
        self._tamper(lambda d: d.update(today_date="2020-01-01"))
        self._restart()
        self.assertEqual(_hh_anchors(self.p), want)

    def test_a_damaged_set_is_not_restored_at_all(self):
        damage = {
            "no time":            lambda d: d.update(hh_anchor_at=""),
            "a time that is not": lambda d: d.update(hh_anchor_at="yesterday"),
            "no battery reading": lambda d: d.update(hh_anchor_soc_pct=None),
            "a text reading":     lambda d: d.update(hh_anchor_soc_pct="61"),
            "a true reading":     lambda d: d.update(hh_anchor_soc_pct=True),
            "a counter missing":  lambda d: d["hh_anchor_lifetime"].pop("home"),
            "a text counter":     lambda d: d["hh_anchor_lifetime"].update(pv="10"),
            "not a set":          lambda d: d.update(hh_anchor_lifetime=[1, 2]),
        }
        for name, change in damage.items():
            with self.subTest(damage=name):
                self._saved()
                self._tamper(change)
                self._restart()
                self.assertEqual(_hh_anchors(self.p), dict.fromkeys(HH_KEYS))
                self.assertFalse(self.p.store.get("hh_anchor_restored"))

    def test_a_file_from_before_this_change_restores_nothing(self):
        self._saved()
        self._tamper(lambda d: [d.pop(k) for k in HH_KEYS])
        self._restart()
        self.assertEqual(_hh_anchors(self.p), dict.fromkeys(HH_KEYS))


class TestTheFirstRowAfterARestart(_HH):
    """Finding 9: restored anchors are used once they are shown not to be stale."""

    def test_it_carries_the_energy_since_the_last_row_and_the_downtime(self):
        anchor = _ago(minutes=12)
        p = _hh_plugin(self.tmp, anchor)
        p.store["hh_anchor_restored"] = True
        p._log_halfhourly_to_db_impl()
        rows = _hh_rows(self.tmp)
        self.assertEqual([r["slot_start"] for r in rows], [anchor])
        self.assertAlmostEqual(rows[0]["home_kwh"], 0.9)
        self.assertFalse(p.store.get("hh_anchor_restored"))

    def _row_already_written(self, start, end):
        import sqlite3
        con = sqlite3.connect(os.path.join(self.tmp, "energy_timeseries.db"))
        con.execute("INSERT INTO halfhourly (slot_start, slot_end, home_kwh) VALUES (?,?,?)",
                    (start, end, 0.5))
        con.commit()
        con.close()

    def test_anchors_older_than_the_last_row_are_never_counted_twice(self):
        # The plugin was killed after writing a row and before saving: the file
        # still holds the anchors that row started from.
        anchor = _ago(minutes=40)
        p = _hh_plugin(self.tmp, anchor)
        self._row_already_written(anchor, _ago(minutes=10))
        p.store["hh_anchor_restored"] = True
        p._log_halfhourly_to_db_impl()
        rows = _hh_rows(self.tmp)
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["home_kwh"], 0.5)             # untouched
        self.assertEqual(p.store["hh_anchor_lifetime"], HH_SNAP1)     # starts again from now
        self.assertFalse(p.store.get("hh_anchor_restored"))
        self.assertEqual(len(_warnings(self.log)), 1)

    def test_anchors_as_new_as_the_last_row_are_used(self):
        anchor = _ago(minutes=12)
        p = _hh_plugin(self.tmp, anchor)
        self._row_already_written(_ago(minutes=42), anchor)
        p.store["hh_anchor_restored"] = True
        p._log_halfhourly_to_db_impl()
        self.assertEqual([r["slot_start"] for r in _hh_rows(self.tmp)][-1], anchor)
        self.assertEqual(len(_hh_rows(self.tmp)), 2)

    def test_a_database_that_cannot_be_read_neither_uses_nor_drops_them(self):
        p = _hh_plugin(self.tmp, _ago(minutes=12), table=False)      # no table to read
        p.store["hh_anchor_restored"] = True
        before = _hh_anchors(p)
        self.assertIsNot(p._log_halfhourly_to_db_impl(), True)
        self.assertEqual(_hh_anchors(p), before)
        self.assertTrue(p.store.get("hh_anchor_restored"))           # asked again next slot
        self.assertTrue([c for c in self.log.call_args_list if c.kwargs.get("level") == "ERROR"])

    def test_the_check_is_made_once_only(self):
        # In ordinary running a merged row (the clocks-back hour) can leave an
        # older row with a later end; that must never re-seed the anchors.
        anchor = _ago(minutes=30)
        p = _hh_plugin(self.tmp, anchor)
        self._row_already_written(_ago(minutes=90), _ago(minutes=5))
        p._log_halfhourly_to_db_impl()                               # no restored flag
        self.assertEqual(len(_hh_rows(self.tmp)), 2)
        self.assertEqual(_warnings(self.log), [])


class TestTheTickSavesTheAnchorsItJustMoved(_TickBase):
    """Finding 9: a kill straight after a row must not leave the old anchors on disk."""

    def test_a_row_is_followed_at_once_by_a_save(self):
        p = self.p
        p._log_halfhourly_to_db.return_value = True
        p._tick(NOW)
        self.assertEqual(p._save_accumulators.call_count, 2)        # the five-minute one and this

    def test_no_row_no_extra_save(self):
        p = self.p
        p._log_halfhourly_to_db.return_value = False
        p._tick(NOW)
        self.assertEqual(p._save_accumulators.call_count, 1)

    def test_the_recorder_says_whether_the_anchors_moved(self):
        folder = _tmpdirs.mkdtemp()
        with patch.object(plugin, "log", MagicMock()):
            moved = _hh_plugin(folder, _ago(minutes=30))
            self.assertIs(moved._log_halfhourly_to_db(), True)
            still = _hh_plugin(_tmpdirs.mkdtemp(), _ago(minutes=30), soc=None)
            self.assertIsNot(still._log_halfhourly_to_db(), True)


# ================================================================
# Audit of batch B, point 1 - every writer of the history holds its lock
# ================================================================

def _lock_noting_writer(module, held, state_lock=None):
    """A stand-in for a module's _atomic_write_json that notes whether the
    history lock (and, if given, a plugin's state lock) is held by the writer,
    then writes as the real one does."""
    real = module._atomic_write_json

    def write(path, data, *a, **k):
        if os.path.basename(path) == "daily_history.json":
            held.append((economics.DAILY_HISTORY_LOCK._is_owned(),
                         state_lock._is_owned() if state_lock is not None else None))
        return real(path, data, *a, **k)
    return write


class TestEveryHistoryWriteHoldsTheHistoryLock(unittest.TestCase):
    """The lock was pinned for the midnight append only. With it taken out of
    economics.update_daily_history the suite stayed green, because every other
    test of the three workers drives them on one thread."""

    def test_the_cost_settle_writes_with_the_lock_held(self):
        folder = _tmpdirs.mkdtemp()
        _write_history(folder, [_settle_row(1)])
        E = economics.Economics(folder, octopus=_Octo(), now_fn=lambda: SETTLE_NOW)
        held = []
        with patch.object(economics, "_atomic_write_json",
                          _lock_noting_writer(economics, held)):
            E._settle_whole_house_costs()
        self.assertEqual(held, [(True, None)])
        self.assertTrue(_read_history(folder)[0]["cost_settled"])
        self.assertFalse(economics.DAILY_HISTORY_LOCK._is_owned())

    def test_the_re_pricing_writes_with_the_lock_held(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        _write_history(p.data_dir, [{"date": "2026-12-03", "grid_export_kwh": 4.0,
                                     "export_rate_p": 9.0,
                                     "export_rate_basis": "provisional"}])
        p._banded_rate_for_day = lambda side, date_str, spans=None: (15.0, "weighted")
        held = []
        with patch.object(plugin, "log"), \
                patch.object(plugin, "_atomic_write_json", _lock_noting_writer(plugin, held)):
            self.assertEqual(p._reprice_provisional_days(), 1)
        self.assertEqual(held, [(True, None)])
        self.assertEqual(_read_history(p.data_dir)[0]["export_rate_p"], 15.0)
        self.assertFalse(economics.DAILY_HISTORY_LOCK._is_owned())

    def test_the_grid_only_backfill_writes_with_the_lock_held(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        _write_history(p.data_dir, [{"date": "2026-12-03", "home_kwh": 20.0}])
        p._banded_rate_for_day = lambda side, date_str, spans=None: (24.4, "weighted")
        held = []
        with patch.object(plugin, "log"), \
                patch.object(plugin, "_atomic_write_json", _lock_noting_writer(plugin, held)):
            self.assertEqual(p._backfill_grid_only_rates(), 1)
        self.assertEqual(held, [(True, None)])
        self.assertEqual(_read_history(p.data_dir)[0]["grid_only_rate_p"], 24.4)


class TestTheMidnightRolloverRunsUnderTheStateLock(unittest.TestCase):
    """_check_midnight reads the network with the lock free and must then take
    it for the rollover itself. Nothing pinned the second half."""

    D1, D2 = DE.D1, DE.D2

    def _plugin(self):
        p = DE._mk(_tmpdirs.mkdtemp(), store={"pv_daily_kwh": 9.0})
        del p.daily_energy
        p._log_halfhourly_to_db = MagicMock()
        return p

    def _run(self, p):
        with patch.object(plugin, "_local_today_str", return_value=self.D2), \
                patch.object(plugin, "log"), patch.object(plugin, "vpp_log"):
            return p._check_midnight()

    def test_the_rollover_itself_is_entered_with_the_lock_held(self):
        p = self._plugin()
        entered = []
        real = p._check_midnight_impl

        def impl(prefetched=None):
            entered.append(p._state_lock._is_owned())
            return real(prefetched=prefetched)
        p._check_midnight_impl = impl
        self.assertTrue(self._run(p))
        self.assertEqual(entered, [True])
        self.assertFalse(p._state_lock._is_owned())

    def test_the_day_is_written_and_the_date_moved_with_the_lock_held(self):
        p = self._plugin()
        held, moved = [], []

        class _Store(dict):
            def __setitem__(store, key, value):
                if key == "today_date":
                    moved.append(p._state_lock._is_owned())
                dict.__setitem__(store, key, value)
        p.store = _Store(p.store)
        with patch.object(plugin, "_atomic_write_json",
                          _lock_noting_writer(plugin, held, p._state_lock)):
            self.assertTrue(self._run(p))
        self.assertEqual(held, [(True, True)])            # history lock, state lock
        self.assertEqual(moved, [True])
        self.assertEqual(p.store["today_date"], self.D2)
        self.assertEqual(_read_history(p.data_dir)[-1]["date"], self.D1)


# ================================================================
# Audit of batch B, point 2 - a failed variables write adds no half-hourly rows
# ================================================================

class TestAFailedVariablesWriteAddsNoRows(_TickBase):
    """The half-hourly row and the summary variables shared one stamp, which
    was set last. A variables write that raised left it unset, the guard put
    the stage back a minute, and each retry wrote another half-hourly row: one
    a minute, each a minute long, for as long as the write kept failing."""

    def _half_an_hour_of_ticks(self, start=10, end=1800, step=10):
        for seconds in range(start, end, step):
            self.p._tick(NOW + seconds)

    def test_no_extra_row_is_written_while_the_variables_fail(self):
        p = self.p
        p._write_energy_summary_variables.side_effect = RuntimeError("no variable server")
        p._tick(NOW)
        self._half_an_hour_of_ticks()
        self.assertEqual(p._log_halfhourly_to_db.call_count, 1)
        self.assertEqual(p.store["last_energy_var"], NOW)

    def test_the_variables_are_tried_again_each_minute_until_they_are_written(self):
        p = self.p
        write = p._write_energy_summary_variables
        write.side_effect = RuntimeError("no variable server")
        p._tick(NOW)
        self.assertEqual(write.call_count, 1)
        p._tick(NOW + 30.0)
        self.assertEqual(write.call_count, 1)             # not on every tick
        p._tick(NOW + plugin.ENERGY_VARS_RETRY_INTERVAL)
        self.assertEqual(write.call_count, 2)             # a minute on, not half an hour
        write.side_effect = None
        p._tick(NOW + 2 * plugin.ENERGY_VARS_RETRY_INTERVAL)
        self.assertEqual(write.call_count, 3)             # written this time
        self._half_an_hour_of_ticks(start=130)
        self.assertEqual(write.call_count, 3)             # and then left alone
        self.assertEqual(p._log_halfhourly_to_db.call_count, 1)

    def test_the_failure_is_logged(self):
        p = self.p
        p._write_energy_summary_variables.side_effect = RuntimeError("no variable server")
        p._tick(NOW)
        self._half_an_hour_of_ticks(end=300)
        lines = _errors(p.logger, "energy summary variables")
        self.assertEqual(len(lines), 1)                   # one traceback, not one a minute
        self.assertIsNotNone(p.logger.error.call_args.kwargs.get("exc_info"))

    def test_the_next_half_hour_is_an_ordinary_one(self):
        p = self.p
        p._write_energy_summary_variables.side_effect = RuntimeError("no variable server")
        p._tick(NOW)
        self._half_an_hour_of_ticks()
        p._write_energy_summary_variables.side_effect = None
        p._tick(NOW + plugin.ENERGY_VAR_INTERVAL)
        self.assertEqual(p._log_halfhourly_to_db.call_count, 2)
        self.assertEqual(p.store["last_energy_var"], NOW + plugin.ENERGY_VAR_INTERVAL)
        self.assertFalse(p.store["energy_vars_due"])

    def test_a_working_pair_runs_once_each_per_half_hour(self):
        p = self.p
        p._tick(NOW)
        self._half_an_hour_of_ticks()
        self.assertEqual(p._log_halfhourly_to_db.call_count, 1)
        self.assertEqual(p._write_energy_summary_variables.call_count, 1)


# ================================================================
# Audit of batch B, point 3 - a stage that mends says so, with the count
# ================================================================

class _Owner:
    """The least a TickStages needs of a plugin."""

    class StopThread(Exception):
        pass

    def __init__(self):
        self.logger = MagicMock()
        self.store  = {}


def _said(logger, needle):
    """The logger.info lines that hold `needle`."""
    return [c.args[0] for c in logger.info.call_args_list if needle in str(c.args[0])]


def _plain_sentence(case, line):
    """What every line written for a person must be."""
    case.assertTrue(line.rstrip().endswith("."), line)
    case.assertNotIn("|", line)
    case.assertNotIn("=", line)
    case.assertTrue(line.isascii(), line)


class TestAStageThatMendsSaysSo(unittest.TestCase):

    def _fail(self, stages, name, now, **kw):
        with stages.guard(name, now, **kw):
            raise RuntimeError("broke")

    def _ok(self, stages, name, now, **kw):
        with stages.guard(name, now, **kw):
            pass

    def test_the_recovery_line_gives_the_count_of_failures_not_yet_reported(self):
        owner  = _Owner()
        stages = tick_stages.TickStages(owner)
        for second in range(0, 50, 10):                   # five failures, one traceback
            self._fail(stages, "hand-back retry", NOW + second)
        self.assertEqual(owner.logger.error.call_count, 1)
        self._ok(stages, "hand-back retry", NOW + 50)
        lines = _said(owner.logger, "working again")
        self.assertEqual(len(lines), 1)
        self.assertIn("hand-back retry", lines[0])
        self.assertIn("4 more times", lines[0])
        _plain_sentence(self, lines[0])
        self._ok(stages, "hand-back retry", NOW + 60)     # said once only
        self.assertEqual(len(_said(owner.logger, "working again")), 1)

    def test_one_failure_not_reported_is_said_in_the_singular(self):
        owner  = _Owner()
        stages = tick_stages.TickStages(owner)
        self._fail(stages, "hand-back retry", NOW)
        self._fail(stages, "hand-back retry", NOW + 10)
        self._ok(stages, "hand-back retry", NOW + 20)
        line = _said(owner.logger, "working again")[0]
        self.assertIn("1 more time after", line)
        _plain_sentence(self, line)

    def test_a_single_failure_already_reported_needs_no_second_line(self):
        owner  = _Owner()
        stages = tick_stages.TickStages(owner)
        self._fail(stages, "hand-back retry", NOW)        # its traceback said it
        self._ok(stages, "hand-back retry", NOW + 10)
        self.assertEqual(_said(owner.logger, "working again"), [])

    def test_a_stage_that_was_only_skipped_has_not_mended(self):
        owner  = _Owner()
        stages = tick_stages.TickStages(owner)
        owner.store["last_thing"] = 0.0
        self._fail(stages, "thing", NOW, stamp="last_thing", interval=3600)
        self._fail(stages, "thing", NOW + 60, stamp="last_thing", interval=3600)
        # The next ticks find the stage not yet due: its body does nothing and
        # its stamp does not move. That is not a recovery.
        for second in (70, 80, 90):
            self._ok(stages, "thing", NOW + second, stamp="last_thing", interval=3600)
        self.assertEqual(_said(owner.logger, "working again"), [])
        with stages.guard("thing", NOW + 120, stamp="last_thing", interval=3600):
            owner.store["last_thing"] = NOW + 120         # it ran, and wrote its stamp
        self.assertEqual(len(_said(owner.logger, "working again")), 1)

    def test_there_is_still_one_traceback_in_ten_minutes_after_a_recovery(self):
        owner  = _Owner()
        stages = tick_stages.TickStages(owner)
        self._fail(stages, "hand-back retry", NOW)
        self._fail(stages, "hand-back retry", NOW + 10)
        self._ok(stages, "hand-back retry", NOW + 20)
        for second in range(30, 600, 10):                 # it breaks again straight away
            self._fail(stages, "hand-back retry", NOW + second)
        self.assertEqual(owner.logger.error.call_count, 1)
        self._fail(stages, "hand-back retry", NOW + 600)
        self.assertEqual(owner.logger.error.call_count, 2)
        self.assertIn("57 more times", owner.logger.error.call_args.args[0])

    def test_a_recovery_line_that_cannot_be_written_does_not_fail_the_stage(self):
        owner  = _Owner()
        stages = tick_stages.TickStages(owner)
        self._fail(stages, "hand-back retry", NOW)
        self._fail(stages, "hand-back retry", NOW + 10)
        owner.logger.info.side_effect = RuntimeError("log file gone")
        self._ok(stages, "hand-back retry", NOW + 20)     # must not raise


class TestATickStageThatMendsSaysSo(_TickBase):

    def test_the_tick_writes_the_recovery_line(self):
        p = self.p
        p._refresh_forecast.side_effect = RuntimeError("bad forecast")
        for minute in range(5):                           # five failures, a minute apart
            p._tick(NOW + 60.0 * minute)
        self.assertEqual(len(_errors(p.logger, "solar forecast")), 1)
        p._refresh_forecast.side_effect = None
        for second in (250.0, 270.0):                     # not due yet: no claim of recovery
            p._tick(NOW + second)
        self.assertEqual(_said(p.logger, "working again"), [])
        p._tick(NOW + 300.0)
        lines = _said(p.logger, "working again")
        self.assertEqual(len(lines), 1)
        self.assertIn("solar forecast", lines[0])
        self.assertIn("4 more times", lines[0])
        p._tick(NOW + 310.0)
        self.assertEqual(len(_said(p.logger, "working again")), 1)


# ================================================================
# Audit of batch B, point 4 - a minute's wait after a fault, for claiming only
# ================================================================

class TestAFaultWaitsAMinuteBeforeTheNextClaim(unittest.TestCase):

    def _plugin(self, owns=False, release_ok=True):
        ex = FS._FakeExecutor(owns=owns)
        ex.release_ok = release_ok
        p = FS._mk_plugin(FS._flux_prefs(), executor=ex)
        p._flux_baseline = MagicMock(return_value={})
        p._policy_discharge_floor_pct = lambda dispatch_event=None: 15.0
        p._flux_supervisor_step = MagicMock(side_effect=RuntimeError("boom"))
        return p, ex

    def _at(self, when):
        return patch.object(plugin.time, "time", return_value=when)

    def test_no_claim_for_a_minute_and_then_a_claim(self):
        p, ex = self._plugin()
        with self._at(NOW), patch.object(plugin, "log"):
            self.assertTrue(p._flux_may_claim())
            p._flux_supervisor_tick()
            self.assertFalse(p._flux_may_claim())
        with self._at(NOW + plugin.FLUX_FAULT_BACKOFF_S - 1):
            self.assertFalse(p._flux_may_claim())
        with self._at(NOW + plugin.FLUX_FAULT_BACKOFF_S):
            self.assertTrue(p._flux_may_claim())
        self.assertLess(plugin.FLUX_FAULT_BACKOFF_S, plugin.FLUX_PREEMPT_COOLDOWN_S)

    def test_it_is_not_a_pre_emption(self):
        p, ex = self._plugin(owns=True)
        with self._at(NOW), patch.object(plugin, "log"):
            p._flux_supervisor_tick()
        self.assertEqual(p.store["flux_preempted_at"], 0.0)
        self.assertEqual(p.store["flux_clear_ticks"], 99)
        self.assertFalse(any(c["supervisor_owns"] for c in ex.calls))

    def test_the_hand_back_is_tried_on_every_tick_of_the_wait(self):
        p, ex = self._plugin(owns=True, release_ok=False)
        with patch.object(plugin, "log"):
            for second in (0, 10, 20):
                with self._at(NOW + second):
                    p._flux_supervisor_tick()
            self.assertEqual(len([c for c in ex.calls if c["target"] is None]), 3)
            self.assertTrue(ex.owns_control)              # not confirmed: the claim is kept
            ex.release_ok = True
            with self._at(NOW + 30):                      # still inside the minute
                self.assertGreater(p._flux_fault_backoff_left(), 0.0)
                p._flux_supervisor_tick()
        self.assertFalse(ex.owns_control)                 # handed back, not waited for

    def test_a_working_step_by_the_owner_is_not_held_up_by_the_wait(self):
        p, ex = self._plugin(owns=True, release_ok=False)
        with self._at(NOW), patch.object(plugin, "log"):
            p._flux_supervisor_tick()                     # fault; the claim is kept
        p._flux_supervisor_step = MagicMock()
        with self._at(NOW + 10), patch.object(plugin, "log"):
            p._flux_supervisor_tick()
        p._flux_supervisor_step.assert_called_once()      # the step still runs each tick

    def test_a_stamp_from_the_future_or_a_damaged_one_never_blocks(self):
        p, ex = self._plugin()
        for stamp in (NOW + 3600.0, "not a time", None, 0.0, -5.0):
            with self.subTest(stamp=stamp), self._at(NOW):
                p.store["flux_fault_at"] = stamp
                self.assertEqual(p._flux_fault_backoff_left(), 0.0)
                self.assertTrue(p._flux_may_claim())

    def test_a_plugin_with_no_stamp_at_all_can_claim(self):
        p, ex = self._plugin()
        p.store.pop("flux_fault_at", None)
        self.assertTrue(p._flux_may_claim())


# ================================================================
# Audit of batch B, lesser points
# ================================================================

class TestTheSupervisorsOwnErrorLineIsLimited(unittest.TestCase):
    """The supervisor catches its own faults and logged a traceback for each:
    one every tick, which is one every ten seconds, for as long as it lasted."""

    def _plugin(self, enabled=True):
        ex = FS._FakeExecutor(owns=False)
        p = FS._mk_plugin(FS._flux_prefs(fluxEnabled=enabled), executor=ex)
        p._flux_baseline = MagicMock(return_value={})
        p._policy_discharge_floor_pct = lambda dispatch_event=None: 15.0
        if enabled:
            p._flux_supervisor_step = MagicMock(side_effect=RuntimeError("boom"))
        else:
            p._flux_recover_while_disabled = MagicMock(side_effect=RuntimeError("boom"))
        return p

    def _ticks(self, p, seconds):
        with patch.object(plugin, "log"):
            for second in seconds:
                with patch.object(plugin.time, "time", return_value=NOW + second):
                    p._flux_supervisor_tick()

    def test_the_first_fault_is_logged_and_the_repeats_are_counted(self):
        for enabled, words in ((True, "Supervisor raised"),
                               (False, "Recovery while switched off raised")):
            with self.subTest(enabled=enabled):
                p = self._plugin(enabled)
                self._ticks(p, range(0, 600, 10))         # sixty faults in ten minutes
                self.assertEqual(p.logger.exception.call_count, 1)
                first = p.logger.exception.call_args.args[0]
                self.assertIn(words, first)
                self.assertNotIn("more time", first)
                self._ticks(p, [600])
                self.assertEqual(p.logger.exception.call_count, 2)
                second = p.logger.exception.call_args.args[0]
                self.assertIn(words, second)
                self.assertIn("59 more times", second)
                _plain_sentence(self, second)

    def test_a_supervisor_that_mends_says_so(self):
        for enabled, who in ((True, "The supervisor"),
                             (False, "Recovery while switched off")):
            with self.subTest(enabled=enabled):
                p = self._plugin(enabled)
                self._ticks(p, (0, 10, 20))
                if enabled:
                    p._flux_supervisor_step = MagicMock()
                else:
                    p._flux_recover_while_disabled = MagicMock()
                self._ticks(p, (30, 40))
                lines = _said(p.logger, "working again")
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].startswith(f"[Flux] {who} is working again."))
                self.assertIn("2 more times", lines[0])
                _plain_sentence(self, lines[0])

    def test_a_clean_supervisor_says_nothing(self):
        p = self._plugin()
        p._flux_supervisor_step = MagicMock()
        self._ticks(p, (0, 10, 20))
        p.logger.exception.assert_not_called()
        self.assertEqual(_said(p.logger, "working again"), [])


class TestTheDuplicateDayWarningIsSaidOnce(unittest.TestCase):

    def _warned(self, logged, date_str):
        return [c for c in logged.call_args_list
                if f"already holds a record for {date_str}" in c.args[0]]

    def test_a_date_met_again_and_again_is_warned_about_once(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        with patch.object(plugin, "log") as logged:
            p._write_daily_history("2026-12-04")
            for _again in range(4):
                p._write_daily_history("2026-12-04")
            self.assertEqual(len(self._warned(logged, "2026-12-04")), 1)
            # A different day met twice is its own warning.
            p._write_daily_history("2026-12-05")
            p._write_daily_history("2026-12-05")
            self.assertEqual(len(self._warned(logged, "2026-12-05")), 1)
        self.assertEqual([r["date"] for r in _read_history(p.data_dir)],
                         ["2026-12-04", "2026-12-05"])


# ================================================================
# Audit of batch D, point 1 - the supervisor and its tick stage keep separate counts
# ================================================================

class TestTheSupervisorAndItsStageCountApart(_TickBase):
    """The supervisor counted its own faults under the name of the tick stage
    that wraps it. It catches them, so the stage saw a clean exit with failures
    not yet reported, and said "working again" on every tick while it still
    failed: about 8,640 false lines a day, each one resetting the count."""

    def setUp(self):
        super().setUp()
        p = self.p
        del p._flux_supervisor_tick                       # the real one, inside the real tick
        p._flux_enabled         = MagicMock(return_value=True)
        p._flux_supervisor_step = MagicMock(side_effect=RuntimeError("boom"))
        p._flux_release         = MagicMock()

    def _tick_at(self, second):
        with patch.object(plugin, "log"), \
                patch.object(plugin.time, "time", return_value=NOW + second):
            self.p._tick(NOW + second)

    def test_a_supervisor_that_keeps_failing_is_never_said_to_be_working(self):
        p = self.p
        for second in (0, 10, 20, 30):
            self._tick_at(second)
        self.assertEqual(p._flux_supervisor_step.call_count, 4)
        self.assertEqual(_said(p.logger, "working again"), [])
        self.assertEqual(p.logger.exception.call_count, 1)        # one traceback
        self.assertEqual(_errors(p.logger, "Flux supervisor"), [])
        # The count is not thrown away: the next report, ten minutes on, carries it.
        self._tick_at(600)
        self.assertEqual(p.logger.exception.call_count, 2)
        self.assertIn("3 more times", p.logger.exception.call_args.args[0])
        self.assertEqual(_said(p.logger, "working again"), [])

    def test_when_it_mends_it_says_so_once(self):
        p = self.p
        for second in (0, 10, 20):
            self._tick_at(second)
        p._flux_supervisor_step = MagicMock()
        for second in (30, 40, 50):
            self._tick_at(second)
        lines = _said(p.logger, "working again")
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("[Flux] The supervisor is working again."))
        self.assertIn("2 more times", lines[0])
        _plain_sentence(self, lines[0])

    def test_a_raise_that_escapes_the_supervisor_is_still_the_stages_to_report(self):
        p = self.p
        p._flux_enabled = MagicMock(side_effect=RuntimeError("no prefs"))
        self._tick_at(0)
        self.assertEqual(len(_errors(p.logger, "Flux supervisor")), 1)
        p._evaluate_manager.assert_called_once()                  # the next stages still ran


# ================================================================
# Audit of batch D, lesser points - a fault's short wait does not give the
# cheap window away
# ================================================================

class TestAFaultDoesNotHandTheCheapWindowToTheFallback(FS._FluxCase):
    """The manager leaves the 2am charge to Flux while Flux "owns control or may
    claim". The one-minute wait after a fault of the supervisor's own made "may
    claim" False, so one fault between 2am and 4:58am started the manager's own
    import, which then stood as another owner and kept Flux out."""

    _call_at = FS.TestDayRateImportStopsThePeakExport._call_at

    def _charging(self, **store):
        p, when = self._at((2, 30), soc=25.0, **store)
        p.store["flux_decision"] = FS.fs.FluxDecision(
            mode=FS.fs.MODE_CHARGE, owns=True, reason="t")
        return p, when

    def _owns(self, p, when):
        return self._call_at(p, when, p._flux_owns_cheap_window)

    def test_one_fault_leaves_the_window_with_flux_while_the_claim_waits(self):
        p, when = self._charging()
        self.assertTrue(self._owns(p, when))
        p._flux_supervisor_step = MagicMock(side_effect=RuntimeError("boom"))
        with patch.object(plugin, "log"):
            self._call_at(p, when, p._flux_supervisor_tick)
        self.assertFalse(self._call_at(p, when, p._flux_may_claim))    # the wait stands
        self.assertTrue(self._owns(p, when))                           # the window is kept
        later = when + timedelta(seconds=plugin.FLUX_FAULT_BACKOFF_S - 1)
        self.assertTrue(self._owns(p, later))
        after = when + timedelta(seconds=plugin.FLUX_FAULT_BACKOFF_S)
        self.assertTrue(self._call_at(p, after, p._flux_may_claim))
        self.assertTrue(self._owns(p, after))

    def test_a_supervisor_that_keeps_failing_gives_the_window_to_the_fallback(self):
        """Not for ever: a window nobody is buying is the worse failure."""
        p, when = self._charging()
        p._flux_supervisor_step = MagicMock(side_effect=RuntimeError("boom"))
        owned = []
        with patch.object(plugin, "log"):
            for second in range(0, int(plugin.FLUX_FAULT_GIVE_UP_S) + 30, 10):
                at = when + timedelta(seconds=second)
                self._call_at(p, at, p._flux_supervisor_tick)
                owned.append((second, self._owns(p, at)))
        self.assertTrue(all(o for s, o in owned if s < plugin.FLUX_FAULT_GIVE_UP_S), owned)
        self.assertFalse(any(o for s, o in owned if s >= plugin.FLUX_FAULT_GIVE_UP_S), owned)
        self.assertGreaterEqual(plugin.FLUX_FAULT_GIVE_UP_S, 2 * plugin.FLUX_FAULT_BACKOFF_S)

    def test_a_run_of_faults_that_ends_starts_a_new_count_next_time(self):
        p, when = self._charging()
        p._flux_supervisor_step = MagicMock(side_effect=RuntimeError("boom"))
        with patch.object(plugin, "log"):
            self._call_at(p, when, p._flux_supervisor_tick)
            p._flux_supervisor_step = MagicMock()                       # it mends
            for second in range(10, int(plugin.FLUX_FAULT_BACKOFF_S) + 20, 10):
                self._call_at(p, when + timedelta(seconds=second), p._flux_supervisor_tick)
            # Twenty minutes on, one more fault: judged on its own, not on the first.
            again = when + timedelta(minutes=20)
            p._flux_supervisor_step = MagicMock(side_effect=RuntimeError("boom"))
            self._call_at(p, again, p._flux_supervisor_tick)
        self.assertFalse(self._call_at(p, again, p._flux_may_claim))
        self.assertTrue(self._owns(p, again))

    def test_a_stand_down_after_a_pre_emption_still_hands_the_window_back(self):
        """Only the fault's own wait is looked past. Somebody else having taken
        the inverter is still a reason for the manager's hold to stay."""
        p, when = self._charging()
        p.store["flux_fault_at"]     = when.timestamp() - 5
        p.store["flux_fault_since"]  = when.timestamp() - 5
        p.store["flux_preempted_at"] = when.timestamp() - 10
        self.assertFalse(self._owns(p, when))
        p.store["flux_preempted_at"] = 0.0
        p.store["flux_clear_ticks"]  = plugin.FLUX_RECLAIM_TICKS - 1
        self.assertFalse(self._owns(p, when))
        p.store["flux_clear_ticks"]  = plugin.FLUX_RECLAIM_TICKS
        self.assertTrue(self._owns(p, when))

    def test_a_damaged_or_future_stamp_never_keeps_the_window(self):
        p, when = self._charging()
        p.store["flux_preempted_at"] = when.timestamp() - 10          # may not claim
        for since in ("not a time", None, 0.0, -5.0, when.timestamp() + 3600):
            with self.subTest(since=since):
                p.store["flux_fault_at"]    = when.timestamp() - 5
                p.store["flux_fault_since"] = since
                self.assertFalse(self._owns(p, when))

    # ---- batch H, point 11: the run of faults is forgotten when Flux lets go ----

    def _one_fault(self, p, when):
        p._flux_supervisor_step = MagicMock(side_effect=RuntimeError("boom"))
        with patch.object(plugin, "log"):
            self._call_at(p, when, p._flux_supervisor_tick)
        self.assertEqual(p.store["flux_fault_since"], when.timestamp())

    def test_switching_flux_off_in_the_middle_of_a_fault_forgets_the_run(self):
        """The first fault of a run was forgotten only by a clean step once the
        wait had passed. Switched off, Flux takes no steps, so the stamp stayed,
        and the next fault after switching on again was judged against it: long
        past the bound, so the window went to the fallback at once."""
        p, when = self._charging()
        self._one_fault(p, when)
        p.pluginPrefs["fluxEnabled"] = False
        p._flux_recover_while_disabled = MagicMock()
        with patch.object(plugin, "log"):
            self._call_at(p, when + timedelta(seconds=10), p._flux_supervisor_tick)
        p._flux_recover_while_disabled.assert_called_once()
        self.assertFalse(p.store.get("flux_fault_since"), "the old run is still remembered")
        self.assertFalse(p.store.get("flux_fault_at"))
        # Switched on again twenty minutes later, and the first step fails.
        p.pluginPrefs["fluxEnabled"] = True
        again = when + timedelta(minutes=20)
        with patch.object(plugin, "log"):
            self._call_at(p, again, p._flux_supervisor_tick)
        self.assertEqual(p.store["flux_fault_since"], again.timestamp())
        self.assertTrue(self._owns(p, again), "one fault gave the window to the fallback")

    def test_it_is_forgotten_even_when_the_recovery_while_off_fails(self):
        p, when = self._charging()
        self._one_fault(p, when)
        p.pluginPrefs["fluxEnabled"] = False
        p._flux_recover_while_disabled = MagicMock(side_effect=RuntimeError("no inverter"))
        with patch.object(plugin, "log"):
            self._call_at(p, when + timedelta(seconds=10), p._flux_supervisor_tick)
        self.assertFalse(p.store.get("flux_fault_since"))

    def test_being_pre_empted_in_the_middle_of_a_fault_forgets_the_run(self):
        p, when = self._charging()
        self._one_fault(p, when)
        with patch.object(plugin, "log"):
            self._call_at(p, when + timedelta(seconds=10),
                          lambda: p._flux_preempt("an Axle window"))
        self.assertFalse(p.store.get("flux_fault_since"))
        # The short wait before claiming again is a different thing and stands.
        self.assertEqual(p.store["flux_fault_at"], when.timestamp())

    def test_a_hand_back_at_the_end_of_the_window_forgets_the_run(self):
        p, when = self._charging()
        self._one_fault(p, when)
        with patch.object(plugin, "log"):
            self._call_at(p, when + timedelta(seconds=10),
                          lambda: p._flux_release("the cheap window has ended"))
        self.assertFalse(p.store.get("flux_fault_since"))

    def test_the_faults_own_hand_back_does_not_forget_it(self):
        """Or every fault would start the count again, and a supervisor that
        keeps failing would keep the window from the fallback for ever."""
        p, when = self._charging()
        self._one_fault(p, when)
        with patch.object(plugin, "log"):
            self._call_at(p, when + timedelta(seconds=10), p._flux_supervisor_tick)
        self.assertEqual(p.store["flux_fault_since"], when.timestamp())


if __name__ == "__main__":
    unittest.main()
