#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plugin_source_split.py
# Description: Guards the split of plugin.py into plugin_*.py mixin files (stage 1:
#              plugin_flux.py, class FluxMixin; stage 2: plugin_vpp.py, class VppMixin;
#              stage 3: plugin_events.py, class OctopusEventsMixin;
#              stage 4: plugin_resilience.py, class ResilienceMixin;
#              stage 5: plugin_dashboard.py, class DashboardMixin;
#              stage 6: plugin_menus.py, class MenusActionsMixin;
#              stage 7: plugin_tariffs.py, class TariffsMixin;
#              stage 8: plugin_accounting.py, class AccountingMixin;
#              stage 9: plugin_import.py, class ImportControlMixin;
#              stage 10: plugin_profile.py, class ProfileMixin;
#              stage 11: plugin_devices.py, class DevicesMixin;
#              stage 12: plugin_manager.py, class ManagerMixin;
#              stage 13: five Axle ledger and VPP daylight methods appended to VppMixin,
#              _cover_track_factor appended to FluxMixin;
#              every plugin_*.py that defines a *Mixin class is covered automatically):
#              the methods are found by the source helper, bound to plugin.py's globals,
#              and defined in one place only.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

import ast
import builtins
import dis
import importlib.util
import inspect
import os
import re
import sys
import types
import unittest
from unittest.mock import MagicMock

_ind = types.ModuleType("indigo")


class _PB:
    class StopThread(Exception):
        pass

    def __init__(self, *a, **k):
        pass


_ind.PluginBase = _PB
_ind.Dict = dict
_ind.List = list
for _a in ("kStateImageSel", "server", "devices", "variables", "variable",
           "kDeviceAction", "activePlugin", "trigger"):
    setattr(_ind, _a, MagicMock())
sys.modules.setdefault("indigo", _ind)

_pm = MagicMock()
sys.modules.setdefault("pymodbus", _pm)
sys.modules.setdefault("pymodbus.client", _pm.client)
sys.modules.setdefault("pymodbus.exceptions", _pm.exceptions)
sys.modules.setdefault("requests", MagicMock())

import plugin                 # noqa: E402
import _plugin_source         # noqa: E402


def _mixins():
    """(source module, class name) for every plugin_*.py *Mixin class the helper finds."""
    out = []
    for path in _plugin_source.plugin_source_files()[1:]:
        modname = os.path.splitext(os.path.basename(path))[0]
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        for n in tree.body:
            if isinstance(n, ast.ClassDef) and n.name.endswith("Mixin"):
                out.append((importlib.import_module(modname), n.name))
    return out


MIXINS = _mixins()

# The fewest methods each mixin may hold. A new mixin has no entry, so this table has to
# be extended when one is added (test_every_mixin_has_a_size_floor).
MIN_METHODS = {"FluxMixin": 46, "VppMixin": 62, "OctopusEventsMixin": 37,
                "ResilienceMixin": 17,
                "DashboardMixin": 22,
                "MenusActionsMixin": 23,
                "TariffsMixin": 33,
                "AccountingMixin": 40,
                "ImportControlMixin": 36,
                "ProfileMixin": 19,
                "DevicesMixin": 10,
                "ManagerMixin": 20}


# Tariff methods that left Plugin in stage 7 (checked by name so none comes back by accident).
TARIFF_METHODS_MOVED = {"_build_tariff_data", "_rates_for_tariff", "_rate_str", "_tariff_line_changed",
                        "_refresh_octopus_rates", "_refresh_flux_rates", "_banded_rate_for_day",
                        "_spans_from_slots", "_update_tariff_device", "_log_tariff_override_setting"}


# Accounting methods that left Plugin in stage 8.
ACCOUNTING_METHODS_MOVED = {"_save_accumulators", "_save_accumulators_locked", "_load_accumulators",
                            "_check_midnight", "_check_midnight_impl", "_write_daily_history",
                            "_resettle_day_money", "_house_cost_step", "_write_cost_variables",
                            "_log_halfhourly_to_db_impl", "_observe_energy_counters",
                            "_compute_export_sync"}


# Import-control methods that left Plugin in stage 9.
IMPORT_METHODS_MOVED = {"_set_import_cutoff", "_restore_import_cutoff", "_drive_cheap_window_import",
                        "_cold_warmup_step", "_force_charge", "_verify_ems_registers",
                        "_check_scheduled_import_impl", "_disengage_to_safe_baseline",
                        "_write_policy_floors", "_policy_discharge_floor_pct",
                        "_reassert_raised_floor", "_hand_back_confirmed"}


# Consumption-profile, away and PV-tracking methods that left Plugin in stage 10.
PROFILE_METHODS_MOVED = {"_is_away", "_refresh_away_state", "_accumulate_home_profile",
                         "_refresh_consumption_profile_impl", "_save_home_profile",
                         "_load_home_profile", "_day_profiles", "_weekly_routine",
                         "_measured_day_uplifts", "_update_pv_tracking", "_pv_unclipped",
                         "_forecast_kwh_between", "_refresh_forecast"}


# Device, variable, folder and trigger methods that left Plugin in stage 11.
DEVICES_METHODS_MOVED = {"_ensure_pause_variable", "_set_device_initial_state", "_trigger_event",
                         "_update_inverter_device", "_update_inverter_device_offline",
                         "_update_manager_device", "_update_forecast_device",
                         "_sigenergy_folder_id", "_ensure_var", "_find_device"}


# Decision-engine methods that left Plugin in stage 12.
MANAGER_METHODS_MOVED = {"_evaluate_manager", "_evaluate_manager_impl", "_hold_dawn_forecast",
                         "_build_manager_snapshot", "_act_on_decision", "_apply_seasonal_override",
                         "_dawn_target_pct", "_solar_refill_outlook", "_set_manager_paused",
                         "_set_flood_prev_target", "_record_bank_first_metrics",
                         "_log_manager_decision", "_event_cover", "_tariff_pending"}


def _own_functions(cls):
    """Every function-like member the class defines itself: plain functions, staticmethods,
    classmethods and properties (a property is a method too, e.g. AccountingMixin._econ)."""
    return {n: a for n, a in vars(cls).items()
            if isinstance(a, (types.FunctionType, staticmethod, classmethod, property))}


def _underlying_functions(attr):
    """The function(s) behind a member: the function itself, a static or class method's
    __func__, or a property's fget, fset and fdel (those that exist)."""
    if isinstance(attr, property):
        return [f for f in (attr.fget, attr.fset, attr.fdel) if f is not None]
    if isinstance(attr, (staticmethod, classmethod)):
        return [attr.__func__]
    return [attr]


class TestThePluginSourceSplit(unittest.TestCase):

    def test_the_helper_finds_a_moved_method_and_a_remaining_one_and_fails_on_a_missing_one(self):
        for name in ("_flux_supervisor_tick", "_vpp_transition", "_poll_axle_account",
                     "_check_saving_sessions", "_apply_storm_result", "get_dashboard_data", "menuShowStatus", "actionPauseManager", "_build_tariff_data", "_write_daily_history", "_verify_ems_registers", "_load_home_profile", "_update_inverter_device", "_evaluate_manager_impl", "_tick"):
            self.assertEqual(_plugin_source.find_method(name).name, name)
        self.assertIn("def _flux_supervisor_tick", _plugin_source.method_source("_flux_supervisor_tick"))
        self.assertIn("def _vpp_transition", _plugin_source.method_source("_vpp_transition"))
        with self.assertRaises(AssertionError):
            _plugin_source.find_method("_no_such_method_zz")

    def test_the_combined_source_holds_every_file(self):
        files = [os.path.basename(p) for p in _plugin_source.plugin_source_files()]
        self.assertEqual(files[0], "plugin.py")
        self.assertIn("plugin_flux.py", files)
        self.assertIn("plugin_vpp.py", files)
        self.assertIn("plugin_events.py", files)
        self.assertIn("plugin_resilience.py", files)
        self.assertIn("plugin_dashboard.py", files)
        self.assertIn("plugin_menus.py", files)
        self.assertIn("plugin_tariffs.py", files)
        self.assertIn("plugin_accounting.py", files)
        self.assertIn("plugin_import.py", files)
        self.assertIn("plugin_profile.py", files)
        self.assertIn("plugin_devices.py", files)
        self.assertIn("plugin_manager.py", files)
        src = _plugin_source.plugin_source()
        self.assertGreaterEqual(len(MIXINS), 2)
        for mod, cname in MIXINS:
            self.assertIn(f"class {cname}:", src)
            self.assertIn(getattr(plugin, cname), plugin.Plugin.__mro__)
        self.assertIn("class Plugin(FluxMixin, VppMixin, OctopusEventsMixin, ResilienceMixin, DashboardMixin, MenusActionsMixin, TariffsMixin, AccountingMixin, ImportControlMixin, ProfileMixin, DevicesMixin, ManagerMixin, indigo.PluginBase)", src)

    def test_every_mixin_has_a_size_floor(self):
        self.assertEqual(sorted(MIN_METHODS), sorted(c for _m, c in MIXINS),
                         "add the new mixin to MIN_METHODS")

    def test_every_moved_method_runs_in_pluginpys_globals(self):
        for mod, cname in MIXINS:
            funcs = _own_functions(getattr(plugin, cname))
            self.assertGreaterEqual(len(funcs), MIN_METHODS[cname], f"{cname} has lost methods")
            for name, attr in funcs.items():
                for f in _underlying_functions(attr):
                    self.assertIs(f.__globals__, vars(plugin), f"{cname}.{name}")
                    self.assertEqual(f.__module__, "plugin", f"{cname}.{name}")

    def test_a_patched_plugin_global_is_seen_by_a_moved_method(self):
        marker = object()
        self.assertIs(plugin.Plugin._flux_supervisor_tick.__globals__["indigo"], plugin.indigo)
        from unittest.mock import patch
        with patch.object(plugin, "_flux_strategy", marker):
            self.assertIs(plugin.Plugin._flux_supervisor_tick.__globals__["_flux_strategy"], marker)
        with patch.object(plugin, "vpp_log", marker):
            self.assertIs(plugin.Plugin._poll_vpp.__globals__["vpp_log"], marker)
        with patch.object(plugin, "_axle_account", marker):
            self.assertIs(plugin.Plugin._poll_axle_account.__globals__["_axle_account"], marker)
        with patch.object(plugin, "fixed_tou_window", marker):
            self.assertIs(plugin.Plugin._happy_hour_slots_by_day.__globals__["fixed_tou_window"], marker)
        with patch.object(plugin, "log", marker):
            self.assertIs(plugin.Plugin._check_saving_sessions.__globals__["log"], marker)
        with patch.object(plugin, "check_storm_level", marker):
            self.assertIs(plugin.Plugin._check_storm_watch.__globals__["check_storm_level"], marker)

    def test_no_method_is_defined_in_two_places(self):
        tree = ast.parse(open(os.path.join(_plugin_source.plugin_dir(), "plugin.py"),
                              encoding="utf-8").read())
        cls  = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Plugin")
        own  = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
        seen = []
        for mod, cname in MIXINS:
            moved = set(_own_functions(getattr(mod, cname)))
            self.assertEqual(sorted(own & moved), [], f"{cname}'s method would be hidden by Plugin's")
            for other_moved, other_name in seen:
                self.assertEqual(sorted(moved & other_moved), [],
                                 f"{cname} and {other_name} both define a method")
            seen.append((moved, cname))
        # And the pure moves left nothing behind in plugin.py's class body.
        self.assertEqual([n for n in own if n.lstrip("_").startswith("flux")], [])
        self.assertEqual([n for n in own if "vpp" in n.lower() or "axle" in n.lower()], [])
        self.assertEqual([n for n in own if re.search(r"happy_hour|saving_session|free_hour", n)], [])
        self.assertEqual([n for n in own if re.search(r"storm|power_cut|lockout|backup_(reserve|written|is)", n)], [])
        self.assertEqual([n for n in own if re.search(r"dashboard|status_page", n, re.I)], [])
        self.assertEqual([n for n in own if re.match(r"(menu|action)", n) or n == "showPluginInfo"], [])
        self.assertEqual([n for n in own if n in TARIFF_METHODS_MOVED], [])
        self.assertEqual([n for n in own if n in ACCOUNTING_METHODS_MOVED], [])
        self.assertEqual([n for n in own if n in IMPORT_METHODS_MOVED], [])
        self.assertEqual([n for n in own if n in PROFILE_METHODS_MOVED], [])
        self.assertEqual([n for n in own if n in DEVICES_METHODS_MOVED], [])
        self.assertEqual([n for n in own if n in MANAGER_METHODS_MOVED], [])

    def test_the_events_mixin_holds_the_helpers_only_it_uses(self):
        """The five helpers whose names do not say happy/saving/free-hour live in the events
        mixin with the code that uses them. This checks where they live, not who calls them:
        when they moved (5.150.8), every caller was inside that code."""
        held = set(_own_functions(plugin.OctopusEventsMixin))
        for name in ("_session_join_verdict", "_session_inside_flux_peak", "_import_rate_at",
                     "_recent_session_history", "_window_of_direction",
                     "_log_saving_session_auto_join_setting", "_happy_hour_window",
                     "_saving_session_window", "_end_happy_hour_import"):
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))

    def test_the_resilience_helper_lives_in_the_resilience_mixin(self):
        """Checks WHERE the helpers live, not who calls them: the storm, power-cut,
        lockout and backup-reserve methods, and the email helper they use, are on
        ResilienceMixin and are not defined in Plugin's own body."""
        held = set(_own_functions(plugin.ResilienceMixin))
        for name in ("_resolve_powercut_email", "_resolve_export_lockout", "_apply_storm_override",
                     "_apply_storm_result", "_set_backup_reserve"):
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))

    def test_the_dashboard_helpers_live_in_the_dashboard_mixin(self):
        """Checks WHERE the methods live, not who calls them: the dashboard data providers,
        the menu callbacks and the seven helpers only they use are on DashboardMixin and
        are not defined in Plugin's own body."""
        held = set(_own_functions(plugin.DashboardMixin))
        for name in ("get_dashboard_data", "menuOpenDashboard", "menuShowDashboardAccess",
                     "_restart_dashboard_if_changed", "_total_kwp", "_compute_daily_economics",
                     "_tariff_sides_payload", "_band_tiers", "_pv_strings_status"):
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))
        self.assertNotIn("get_dashboard_vpp", held)       # stays on VppMixin

    def test_the_menu_and_action_callbacks_live_in_the_menus_mixin(self):
        """Checks WHERE the callbacks live, not who calls them: the plugin menu items and
        action callbacks (showPluginInfo included) are on MenusActionsMixin and not
        defined in Plugin's own body, while the lifecycle and ConfigUi methods stay there."""
        held = set(_own_functions(plugin.MenusActionsMixin))
        for name in ("menuShowStatus", "menuSelfTest", "showPluginInfo", "menuToggleTimestamps",
                     "actionPauseManager", "actionForceExport", "actionReviewDayRateExportBlock"):
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))
        for name in ("startup", "shutdown", "runConcurrentThread", "validatePrefsConfigUi",
                     "closedPrefsConfigUi", "deviceStartComm"):
            self.assertNotIn(name, held)
            self.assertIn(name, vars(plugin.Plugin))

    # Names Plugin gets from indigo.PluginBase (or Indigo at run time) that the test stub of
    # PluginBase does not define, so hasattr(plugin.Plugin, name) cannot see them.
    PLUGINBASE_NAMES = {
        "sleep":             "PluginBase.sleep: interruptible sleep, raises StopThread on shutdown",
        "savePluginPrefs":   "PluginBase.savePluginPrefs: writes pluginPrefs to disk",
        "pluginPrefs":       "PluginBase: the plugin's saved preferences, set by Indigo",
        "pluginVersion":     "PluginBase: PluginVersion read from Info.plist by Indigo",
        "pluginId":          "PluginBase: the bundle id read from Info.plist by Indigo",
        "pluginDisplayName": "PluginBase: the display name read from Info.plist by Indigo",
        "logger":            "PluginBase: the standard logging.Logger Indigo attaches",
    }

    @staticmethod
    def _unresolved_self_uses(sources, cls, allow):
        """[(file label, name)] for every self.<name> load, call target included, in the class
        bodies of `sources` ({label: source text}) that is not a class attribute of cls, not
        an instance attribute assigned anywhere in `sources` (self.X = / += / annotated /
        tuple, for and with targets) and not in allow."""
        def is_self(n):
            return isinstance(n, ast.Name) and n.id == "self"
        trees = {label: ast.parse(text) for label, text in sources.items()}
        inst = set()
        for tree in trees.values():
            for n in ast.walk(tree):
                if (isinstance(n, ast.Attribute) and is_self(n.value)
                        and isinstance(n.ctx, (ast.Store, ast.Del))):
                    inst.add(n.attr)
        bad = []
        for label, tree in trees.items():
            for c in tree.body:
                if not isinstance(c, ast.ClassDef):
                    continue
                for n in ast.walk(c):
                    if (isinstance(n, ast.Attribute) and is_self(n.value)
                            and isinstance(n.ctx, ast.Load)
                            and not hasattr(cls, n.attr) and n.attr not in inst
                            and n.attr not in allow):
                        bad.append((label, n.attr))
        return sorted(set(bad))

    def test_every_self_name_a_method_uses_resolves_on_plugin(self):
        """A method moved to a mixin keeps calling self.<name>(...). Each such name (and any
        other self.<name> load) must be a method, property or class attribute of
        plugin.Plugin, an instance attribute assigned somewhere in the plugin files, or in
        PLUGINBASE_NAMES. A misspelt or dropped method fails here, not in the house."""
        sources = {}
        for path in _plugin_source.plugin_source_files():
            with open(path, encoding="utf-8") as fh:
                sources[os.path.basename(path)] = fh.read()
        self.assertGreaterEqual(len(sources), 1 + len(MIXINS))
        bad = self._unresolved_self_uses(sources, plugin.Plugin, self.PLUGINBASE_NAMES)
        self.assertEqual(bad, [], "self.<name> used but not defined on Plugin")

    def test_the_self_name_scan_can_fail(self):
        """Prove the scan above bites: a misspelt method, a misspelt call target passed as a
        callback and a dropped method are reported; a real method, an instance attribute
        and an allow-listed name are not."""
        class Host:
            def real(self): pass
        src = ("class M:\n"
               "    def a(self):\n"
               "        self.real()\n"
               "        self.inst = 1\n"
               "        self.inst += 1\n"
               "        self.sleep(1)\n"
               "        self.misspelt_call()\n"
               "        threading.Thread(target=self._worker_typo)\n"
               "        return self.inst, self.dropped_method\n")
        bad = self._unresolved_self_uses({"m.py": src}, Host, {"sleep": "stub lacks it"})
        self.assertEqual(bad, [("m.py", "_worker_typo"), ("m.py", "dropped_method"),
                               ("m.py", "misspelt_call")])

    def test_the_tariff_methods_live_in_the_tariffs_mixin(self):
        """Checks WHERE the methods live, not who calls them: the tariff, rate-band and
        Octopus refresh methods are on TariffsMixin and not in Plugin's own body, while the
        class-level tables they read, and the accounting and decision methods that use them,
        stay on Plugin."""
        held = set(_own_functions(plugin.TariffsMixin))
        for name in TARIFF_METHODS_MOVED:
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))
        for name in ("_BAND_SIDES", "_BAND_AGREEMENT", "_RATE_FIELDS", "_FLUX_SIDE_NAMES",
                     "_TIER_LABELS", "GRID_ONLY_BACKFILL_FETCHES"):
            self.assertIn(name, vars(plugin.Plugin))
        # Stage 8 moved the accounting ones (_resettle_day_money, _house_cost_prices,
        # _shadow_tariff_baseline) to AccountingMixin; the decision ones stay on Plugin.
        # Stage 12 moved _tariff_pending to ManagerMixin with the rest of the decision engine.
        self.assertNotIn("_tariff_pending", held)
        self.assertIn("_tariff_pending", vars(plugin.ManagerMixin))
        # Stage 9 moved the day-rate import records to ImportControlMixin.
        for name in ("_note_day_rate_import", "_day_rate_import_today"):
            self.assertNotIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))
        for name in ("_resettle_day_money", "_house_cost_prices", "_shadow_tariff_baseline"):
            self.assertNotIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))

    def test_the_accounting_methods_live_in_the_accounting_mixin(self):
        """Checks WHERE the methods live, not who calls them: the saved totals, the midnight
        roll-over, the daily history, the house cost ledger and the time-series writer are on
        AccountingMixin and not in Plugin's own body, while the lifecycle, the tick, the
        Modbus poll and the decision engine stay on Plugin."""
        held = set(_own_functions(plugin.AccountingMixin))
        self.assertIsInstance(vars(plugin.AccountingMixin)["_econ"], property)
        self.assertIn("_econ", held)
        self.assertNotIn("_econ", vars(plugin.Plugin))
        for name in ACCOUNTING_METHODS_MOVED:
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))
        for name in ("_tick", "_poll_modbus", "_apply_modbus_result",
                     "shutdown", "startup", "_backup_data_dir"):
            self.assertNotIn(name, held)
            self.assertIn(name, vars(plugin.Plugin))
        for name in ("_evaluate_manager_impl", "_act_on_decision"):   # ManagerMixin since stage 12
            self.assertNotIn(name, held)
            self.assertIn(name, vars(plugin.ManagerMixin))
        # Stage 10 moved the home-profile load and save to ProfileMixin.
        for name in ("_save_home_profile", "_load_home_profile"):
            self.assertNotIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))

    def test_the_import_control_methods_live_in_the_import_mixin(self):
        """Checks WHERE the methods live, not who calls them: the cutoff, cheap-window,
        cold warm-up, scheduled-import and register-check methods (and the discharge floor
        writers) are on ImportControlMixin and not in Plugin's own body, while the decision
        engine and the stop and sleep paths stay on Plugin."""
        held = set(_own_functions(plugin.ImportControlMixin))
        for name in IMPORT_METHODS_MOVED:
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))
        for name in ("_hand_back_for_stop", "prepare_to_sleep", "shutdown"):
            self.assertNotIn(name, held)
            self.assertIn(name, vars(plugin.Plugin))
        for name in ("_act_on_decision", "_evaluate_manager_impl", "_build_manager_snapshot",
                     "_set_flood_prev_target", "_record_bank_first_metrics"):   # ManagerMixin since stage 12
            self.assertNotIn(name, held)
            self.assertIn(name, vars(plugin.ManagerMixin))

    def test_the_profile_methods_live_in_the_profile_mixin(self):
        """Checks WHERE the methods live, not who calls them: the consumption profile, away
        detection, PV tracking and forecast refresh methods are on ProfileMixin and not in
        Plugin's own body, while the decision engine's dawn and seasonal-floor code and the
        power-cut outlook stay on Plugin. __init__ reaches
        _load_home_profile through self, so it resolves through the mixin."""
        held = set(_own_functions(plugin.ProfileMixin))
        for name in PROFILE_METHODS_MOVED:
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))
        self.assertNotIn("__init__", held)
        self.assertIn("__init__", vars(plugin.Plugin))
        for name in ("_hold_dawn_forecast", "_apply_seasonal_override", "_dawn_target_pct",
                     "_solar_refill_outlook"):   # ManagerMixin since stage 12
            self.assertNotIn(name, held)
            self.assertIn(name, vars(plugin.ManagerMixin))
        self.assertIs(plugin.Plugin._load_home_profile, plugin.ProfileMixin._load_home_profile)

    def test_the_device_and_variable_methods_live_in_the_devices_mixin(self):
        """Checks WHERE the methods live, not who calls them: the device state writers, the
        variable and folder helpers and the plugin-event firer are on DevicesMixin and not in
        Plugin's own body, while the names Indigo calls (deviceStartComm, deviceStopComm,
        didDeviceCommPropertyChange, triggerStartProcessing, triggerStopProcessing), the
        pause control, the site config writer and the pack count stay on Plugin."""
        held = set(_own_functions(plugin.DevicesMixin))
        for name in DEVICES_METHODS_MOVED:
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))
        for name in ("deviceStartComm", "deviceStopComm", "didDeviceCommPropertyChange",
                     "triggerStartProcessing", "triggerStopProcessing",
                     "_write_site_config", "_pack_count"):
            self.assertNotIn(name, held)
            self.assertIn(name, vars(plugin.Plugin))
        for name in ("_set_manager_paused", "_hold_dawn_forecast"):   # ManagerMixin since stage 12
            self.assertNotIn(name, held)
            self.assertIn(name, vars(plugin.ManagerMixin))

    def test_the_decision_engine_methods_live_in_the_manager_mixin(self):
        """Checks WHERE the methods live, not who calls them: evaluation, the decision, the
        snapshot, the bank-first metrics and the pause control are on ManagerMixin and not in
        Plugin's own body, while the lifecycle, the tick, the Modbus poll, the shared price helper
        and the notification helpers stay."""
        held = set(_own_functions(plugin.ManagerMixin))
        for name in MANAGER_METHODS_MOVED:
            self.assertIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))
        for name in ("__init__", "startup", "shutdown", "runConcurrentThread", "_tick",
                     "_poll_modbus", "_apply_modbus_result", "_init_modules", "_get_data_dir",
                     "_send_pushover", "_wear_p_per_kwh", "variableUpdated"):
            self.assertNotIn(name, held)
            self.assertIn(name, vars(plugin.Plugin))
        # Stage 13 moved the ledger and VPP daylight methods to VppMixin, the cover factor to FluxMixin.
        for name in ("_check_ledger_freshness", "_window_for_event_date", "_ledger_has_figure_for",
                     "_event_is_daytime", "_export_is_daylight", "_cover_track_factor"):
            self.assertNotIn(name, held)
            self.assertNotIn(name, vars(plugin.Plugin))

    def test_the_ledger_vpp_and_cover_methods_were_appended_to_the_existing_mixins(self):
        """Stage 13: moves INTO existing mixins. The Axle ledger and VPP daylight methods are
        the last five on VppMixin, in their original order; _cover_track_factor is the last
        on FluxMixin; _wear_p_per_kwh, shared by the manager and Flux, stays on Plugin."""
        vpp = _own_functions(plugin.VppMixin)
        self.assertEqual(list(vpp)[-5:], ["_check_ledger_freshness", "_window_for_event_date",
                                          "_ledger_has_figure_for", "_event_is_daytime",
                                          "_export_is_daylight"])
        self.assertEqual(list(_own_functions(plugin.FluxMixin))[-1], "_cover_track_factor")
        self.assertIn("_wear_p_per_kwh", vars(plugin.Plugin))
        self.assertNotIn("_wear_p_per_kwh", _own_functions(plugin.FluxMixin))

    def _every_code_object(self, code):
        yield code
        for c in code.co_consts:
            if isinstance(c, types.CodeType):
                yield from self._every_code_object(c)

    def test_every_name_indigo_or_the_dashboard_calls_by_name_is_on_the_class(self):
        """Indigo reaches <CallbackMethod> and list method= names, and the web dashboard
        reaches _plugin_ref.<name>, by name at run time. A method that moves to a mixin
        (or is renamed) must still be callable on plugin.Plugin."""
        here   = _plugin_source.plugin_dir()
        wanted = {}
        for fname in ("Actions.xml", "MenuItems.xml", "Devices.xml", "Events.xml", "PluginConfig.xml"):
            with open(os.path.join(here, fname), encoding="utf-8") as fh:
                text = fh.read()
            for n in re.findall(r"<CallbackMethod>\s*([A-Za-z_]\w*)\s*</CallbackMethod>", text):
                wanted.setdefault(n, f"{fname} CallbackMethod")
            for n in re.findall(r"""\bmethod\s*=\s*["']([A-Za-z_]\w*)["']""", text):
                wanted.setdefault(n, f"{fname} method=")
        n_xml = len(wanted)
        with open(os.path.join(here, "web_dashboard.py"), encoding="utf-8") as fh:
            for n in re.findall(r"_plugin_ref\.([A-Za-z_]\w*)", fh.read()):
                wanted.setdefault(n, "web_dashboard.py _plugin_ref")
        self.assertGreater(n_xml, 20, "the XML scan found almost nothing: it is not looking")
        self.assertGreaterEqual(len(wanted) - n_xml, 5, "the dashboard scan found almost nothing")
        missing = sorted(f"{n} ({src})" for n, src in wanted.items()
                         if not callable(getattr(plugin.Plugin, n, None)))
        self.assertEqual(missing, [], "named by Indigo or the dashboard but not callable on Plugin")

    def _scan_global_loads(self, cls):
        """Every (method name, global name) a mixin class loads, walking each method's code
        object AND every nested one (lambdas, comprehensions, genexprs, inner defs).
        The one scan both the globals-exist test and its self-test use."""
        loads = []
        for name, attr in _own_functions(cls).items():
            for f in _underlying_functions(attr):
                for code in self._every_code_object(f.__code__):
                    for ins in dis.get_instructions(code):
                        if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                            loads.append((name, ins.argval))
        return loads

    def test_every_global_a_mixin_method_loads_exists_in_plugin_or_builtins(self):
        """The net that replaces ruff's F821 for the mixin files: names are looked up in
        plugin.py's globals, so each one a method loads must be defined there."""
        known = set(vars(plugin)) | set(vars(builtins))
        for mod, cname in MIXINS:
            cls   = getattr(mod, cname)
            loads = self._scan_global_loads(cls)
            for name, g in loads:
                self.assertIn(g, known, f"{cname}.{name} loads {g!r}, which plugin.py does not define")
            # A per-mixin floor: at least 2 loads per method it is required to hold, so a
            # scan that stops looking fails whatever the mixin's size.
            self.assertGreaterEqual(len(loads), 2 * MIN_METHODS[cname],
                                    f"the scan of {cname} found almost nothing: it is not looking")

    def test_the_global_scan_can_fail(self):
        """Prove the real scan bites, nested code included: the only undefined global in
        each case sits inside a lambda, a genexpr or an inner def, and is reported
        against its method. The clean method is not reported."""
        ns = {}
        exec("class Synth:\n"
             "    def clean(self):\n"
             "        return len([x for x in range(3)])\n"
             "    def in_lambda(self):\n"
             "        return (lambda: zz_in_lambda)()\n"
             "    def in_genexpr(self):\n"
             "        return sum(zz_in_genexpr for _ in range(2))\n"
             "    def in_inner_def(self):\n"
             "        def inner():\n"
             "            return [zz_in_inner for _ in (1,)]\n"
             "        return inner()\n", ns)
        loads    = self._scan_global_loads(ns["Synth"])
        undefined = {(m, g) for m, g in loads if g not in set(vars(builtins))}
        self.assertEqual(undefined, {("in_lambda", "zz_in_lambda"),
                                     ("in_genexpr", "zz_in_genexpr"),
                                     ("in_inner_def", "zz_in_inner")})

    def test_importing_plugin_twice_does_not_repoint_the_first_modules_methods(self):
        path = os.path.join(_plugin_source.plugin_dir(), "plugin.py")
        spec = importlib.util.spec_from_file_location("plugin_second_copy", path)
        two  = importlib.util.module_from_spec(spec)
        sys.modules["plugin_second_copy"] = two
        try:
            spec.loader.exec_module(two)
        finally:
            sys.modules.pop("plugin_second_copy", None)
        self.assertIsNot(two.Plugin, plugin.Plugin)
        for mod_unused, cname in MIXINS:
            self.assertIsNot(getattr(two, cname), getattr(plugin, cname))
        for mod in (plugin, two):
            for _m, cname in MIXINS:
                for name in _own_functions(getattr(mod, cname)):
                    for f in _underlying_functions(inspect.getattr_static(mod.Plugin, name)):
                        self.assertIs(f.__globals__, vars(mod), f"{mod.__name__}.{cname}.{name}")
        # and the shared source mixins were never touched
        for src_mod, cname in MIXINS:
            for name, attr in _own_functions(getattr(src_mod, cname)).items():
                for f in _underlying_functions(attr):
                    self.assertIsNot(f.__globals__, vars(plugin), f"{cname}.{name}")


class TestBindToPluginGlobals(unittest.TestCase):
    """_bind_to_plugin_globals on a synthetic class: every branch, every copied field."""

    def setUp(self):
        self.g = {"__name__": "fake_module", "X": 7}
        ns = {}
        exec("""
class Src:
    \"\"\"class doc\"\"\"
    marker = 5
    def plain(self, a, b=2, *, k=3) -> int:
        \"\"\"plain doc\"\"\"
        return X + a + b + k
    @staticmethod
    def stat(a, b=4):
        return X + a + b
    @classmethod
    def clas(cls, a, *, k=6):
        return X + a + k
    @property
    def prop(self):
        \"\"\"prop doc\"\"\"
        return X + self._v
    @prop.setter
    def prop(self, v):
        self._v = X + v
    @prop.deleter
    def prop(self):
        self._v = X
""", ns)
        self.src = ns["Src"]
        self.src.plain.extra = "attr"
        self.src.plain.__module__ = "src_module"
        self.new = plugin._bind_to_plugin_globals(self.src, self.g)

    def test_it_returns_a_new_class_and_leaves_the_source_alone(self):
        self.assertIsNot(self.new, self.src)
        self.assertEqual(self.new.__name__, "Src")
        self.assertEqual(self.new.__module__, "fake_module")
        self.assertIsNot(self.src.plain.__globals__, self.g)
        self.assertEqual(self.new.marker, 5)
        self.assertEqual(self.new.__doc__, "class doc")

    def test_plain_function(self):
        f = self.new.__dict__["plain"]
        self.assertIs(f.__globals__, self.g)
        self.assertEqual(f.__defaults__, (2,))
        self.assertEqual(f.__kwdefaults__, {"k": 3})
        self.assertEqual(f.__qualname__, "Src.plain")
        self.assertEqual(f.__doc__, "plain doc")
        self.assertEqual(f.__module__, "fake_module")
        self.assertEqual(f.__annotations__, {"return": int})
        self.assertEqual(f.extra, "attr")
        self.assertEqual(self.new().plain(1), 7 + 1 + 2 + 3)

    def test_staticmethod(self):
        a = self.new.__dict__["stat"]
        self.assertIsInstance(a, staticmethod)
        self.assertIs(a.__func__.__globals__, self.g)
        self.assertEqual(a.__func__.__defaults__, (4,))
        self.assertEqual(a.__func__.__qualname__, "Src.stat")
        self.assertEqual(self.new.stat(1), 7 + 1 + 4)

    def test_classmethod(self):
        a = self.new.__dict__["clas"]
        self.assertIsInstance(a, classmethod)
        self.assertIs(a.__func__.__globals__, self.g)
        self.assertEqual(a.__func__.__kwdefaults__, {"k": 6})
        self.assertIs(self.new.clas.__self__, self.new)
        self.assertEqual(self.new.clas(1), 7 + 1 + 6)

    def test_property_getter_setter_and_deleter(self):
        pr = self.new.__dict__["prop"]
        self.assertIsInstance(pr, property)
        for fn in (pr.fget, pr.fset, pr.fdel):
            self.assertIs(fn.__globals__, self.g)
        self.assertEqual(pr.__doc__, "prop doc")
        o = self.new()
        o.prop = 1
        self.assertEqual(o._v, 8)
        self.assertEqual(o.prop, 15)
        del o.prop
        self.assertEqual(o._v, 7)

    def test_a_property_with_only_a_getter_stays_read_only(self):
        ns = {}
        exec("class R:\n    @property\n    def p(self):\n        return X\n", ns)
        new = plugin._bind_to_plugin_globals(ns["R"], self.g)
        pr = new.__dict__["p"]
        self.assertIsNone(pr.fset)
        self.assertIsNone(pr.fdel)
        self.assertEqual(new().p, 7)

    def test_a_closure_cell_survives(self):
        ns = {}
        exec("class C:\n    def m(self):\n        return __class__.__name__\n", ns)
        new = plugin._bind_to_plugin_globals(ns["C"], self.g)
        self.assertIsNotNone(new.__dict__["m"].__closure__)


if __name__ == "__main__":
    unittest.main()
