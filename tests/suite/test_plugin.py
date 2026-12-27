#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plugin.py
# Description: Unit tests for plugin.py module-level helpers that run without Indigo.
#              Mocks indigo + pymodbus so plugin.py imports standalone, then exercises
#              the config-coercion helpers (_as_float / _as_int) — the hot-path guards
#              that turn a blank/None/non-numeric config field into the default instead
#              of a ValueError/TypeError during battery evaluate.
# Author:      CliveS & Claude Opus 4.8
# Date:        06-06-2026
# Version:     1.0

import ast
import os
import sys
import threading
import time
import sqlite3
import tempfile
import _tmpdirs
import logging
import types
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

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
for _attr in ("kStateImageSel", "server", "devices", "variables", "kDeviceAction",
              "kDimmerRelayAction", "kSensorAction", "kUniversalAction", "activePlugin"):
    setattr(_indigo, _attr, MagicMock())
sys.modules["indigo"] = _indigo

# setdefault, not assignment — an unconditional assignment made the combined
# suite ordering-dependent (this file would clobber the pymodbus stub another
# test file had already installed and imported against).
_pm = MagicMock()
sys.modules.setdefault("pymodbus", _pm)
sys.modules.setdefault("pymodbus.client", sys.modules["pymodbus"].client)
sys.modules.setdefault("pymodbus.exceptions", sys.modules["pymodbus"].exceptions)
sys.modules.setdefault("requests", MagicMock())

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))
import plugin   # noqa: E402


class TestConfigCoercion(unittest.TestCase):
    """_as_float / _as_int — value path, fallback path, and the v5.26.1 fix where a
    STRING fallback (e.g. '94') must be coerced, not leaked into arithmetic."""

    # --- _as_float value path ---
    def test_as_float_valid_string(self):
        self.assertEqual(plugin._as_float("12.5", 0.0), 12.5)

    def test_as_float_valid_number(self):
        self.assertEqual(plugin._as_float(7, 0.0), 7.0)

    # --- _as_float fallback path ---
    def test_as_float_blank_returns_numeric_fallback(self):
        self.assertEqual(plugin._as_float("", 35.04), 35.04)

    def test_as_float_none_returns_fallback(self):
        self.assertEqual(plugin._as_float(None, 1.0), 1.0)

    def test_as_float_garbage_returns_fallback(self):
        self.assertEqual(plugin._as_float("on", 4.0), 4.0)

    def test_as_float_string_fallback_is_coerced(self):
        # The bug fixed in v5.26.1: callers pass string defaults ('94', '35.04');
        # a blank field must yield a FLOAT, not the raw string (which then hit
        # `_as_float(blank,'94') / 100.0` -> TypeError on the evaluate path).
        result = plugin._as_float("", "94")
        self.assertEqual(result, 94.0)
        self.assertIsInstance(result, float)
        # And it must survive the arithmetic that crashed before.
        self.assertAlmostEqual(plugin._as_float("", "94") / 100.0, 0.94)

    # --- _as_int ---
    def test_as_int_valid(self):
        self.assertEqual(plugin._as_int("5", 0), 5)

    def test_as_int_blank_returns_fallback(self):
        self.assertEqual(plugin._as_int("", 30), 30)

    def test_as_int_string_fallback_is_coerced(self):
        result = plugin._as_int("", "30")
        self.assertEqual(result, 30)
        self.assertIsInstance(result, int)

    def test_as_int_garbage_returns_fallback(self):
        self.assertEqual(plugin._as_int("port", 8080), 8080)

    # --- _num_state: real number stored + decimalPlaces hint, no uiValue ---
    def test_num_state_rounds_value_with_dp(self):
        st = plugin._num_state("batterySoc", 99.59999999999999, 1)
        self.assertEqual(st["key"], "batterySoc")
        self.assertEqual(st["value"], 99.6)
        self.assertEqual(st["decimalPlaces"], 1)
        self.assertNotIn("uiValue", st)               # avoids a <state>_ui history column

    def test_num_state_guards_bad_value(self):
        st = plugin._num_state("x", None, 2)
        self.assertEqual(st["value"], 0.0)
        self.assertEqual(st["decimalPlaces"], 2)


class TestSolarOverflowShadow(unittest.TestCase):
    """The SOC-target and tariff comparison must remain reporting-only."""

    @staticmethod
    def _shadow_plugin(live_pct, shadow_pct, live_export_kw, shadow_export_kw):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.pluginPrefs = {"solarOverflowShadowEnabled": True,
                         "solarOverflowShadowTargetSoc": shadow_pct}
        p.store = {"shadow_95_export_foregone_kwh": 0.0, "shadow_95_samples": 0,
                   "shadow_skip_reason": ""}
        p.logger = MagicMock()
        p.manager = MagicMock()
        p.manager._calculate_24h_balance.return_value = object()
        p.manager._check_solar_overflow.return_value = types.SimpleNamespace(
            export_kw=shadow_export_kw)
        snap = types.SimpleNamespace(storm_active=False,
                                     solar_overflow_target_pct=live_pct)
        live = types.SimpleNamespace(action=plugin.ACTION_SOLAR_OVERFLOW,
                                     export_kw=live_export_kw)
        return p, snap, live

    def test_pacing_shadow_accumulates_only_the_export_delta(self):
        # Live 90 is the LOOSER target, so it exports more and the stricter 95
        # shadow is the one withholding.
        p, snap, live = self._shadow_plugin(90.0, 95.0, 2.5, 1.5)

        p._record_solar_overflow_shadow(snap, live)

        self.assertEqual(p.store["shadow_95_samples"], 1)
        self.assertAlmostEqual(p.store["shadow_95_export_foregone_kwh"], 1.0 / 60.0)
        self.assertEqual(snap.solar_overflow_target_pct, 90.0)  # copy, never mutate live snapshot

    def test_delta_is_signed_from_the_targets_not_from_live_being_looser(self):
        """v5.106.0. Live 95 vs a 90 shadow: the SHADOW is now the looser one.

        Before v5.106.0 the delta was `live - shadow` clamped at zero, which is
        only correct while live is the looser target. Once the live target moved
        to 95 that expression could only ever produce 0.0, so a working shadow
        would have recorded a run of honest-looking zeroes.
        """
        p, snap, live = self._shadow_plugin(95.0, 90.0, 1.5, 2.5)

        p._record_solar_overflow_shadow(snap, live)

        self.assertEqual(p.store["shadow_95_samples"], 1)
        self.assertAlmostEqual(p.store["shadow_95_export_foregone_kwh"], 1.0 / 60.0)

    def test_equal_targets_record_a_reason_instead_of_a_silent_zero(self):
        """The fault this replaces: no samples, no explanation, for a fortnight."""
        p, snap, live = self._shadow_plugin(95.0, 95.0, 2.5, 1.5)

        p._record_solar_overflow_shadow(snap, live)

        self.assertEqual(p.store["shadow_95_samples"], 0)
        self.assertIn("equals the live target", p.store["shadow_skip_reason"])

    def test_a_live_target_away_from_ninety_no_longer_kills_the_experiment(self):
        """The exact regression: live 95 used to fail `abs(live - 90) > 0.01`."""
        p, snap, live = self._shadow_plugin(95.0, 90.0, 2.5, 1.5)

        p._record_solar_overflow_shadow(snap, live)

        self.assertEqual(p.store["shadow_95_samples"], 1)
        self.assertEqual(p.store["shadow_skip_reason"], "")

    def test_tariff_baseline_requires_complete_price_coverage(self):
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "energy_timeseries.db")
            con = sqlite3.connect(db)
            con.execute("""CREATE TABLE halfhourly (
                slot_end TEXT, grid_import_kwh REAL, tracker_price_p REAL, agile_price_p REAL)""")
            con.executemany("INSERT INTO halfhourly VALUES (?,?,?,?)", [
                ("2026-09-17T15:30:00", 1.0, 25.0, 10.0),
                ("2026-09-17T16:00:00", 2.0, 25.0, 30.0),
                ("2026-09-17T18:00:00", 1.0, 25.0, None),
            ])
            con.commit()
            con.close()
            p = plugin.Plugin.__new__(plugin.Plugin)
            p.data_dir = td
            p.logger = MagicMock()

            result = p._shadow_tariff_baseline("2026-09-17")

        self.assertEqual(result["evening_import_kwh"], 3.0)
        self.assertEqual(result["priced_import_kwh"], 3.0)
        self.assertEqual(result["missing_price_slots"], 1)
        self.assertIsNone(result["tracker_cost_gbp"])
        self.assertIsNone(result["agile_cost_gbp"])


class TestDriveVppExport(unittest.TestCase):
    """_drive_vpp_export sub-mode decision: bank-surplus (mode 0x02 + charge cap)
    when daytime PV surplus >= export target, else discharge (0x05 daytime /
    0x06 dark). Charge cap = surplus - target, clamped >= 0. Hysteresis holds the
    sub-mode in the band around the target."""

    TARGET_W = 4000   # maxExportKw 4.0

    # A real solar day (07-Sep-2026): dawn 08:00, last generating slot 19:00 local.
    # NOON and MIDNIGHT are passed as the clock so the daytime/dark split is decided
    # by the same code production uses, not by a flag the test sets.
    NOON     = datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)   # 13:00 BST
    MIDNIGHT = datetime(2026, 9, 7, 23, 30, tzinfo=timezone.utc)  # 00:30 BST, past dusk

    @staticmethod
    def solar_day_forecast():
        """_dawn_times + hourly slots for 07-Sep-2026: generating 08:00 to 19:00 local.

        With the 8th as "tomorrow", as every real forecast carries it: MIDNIGHT
        below is 00:30 BST on the 8th, and since the 06-12-2026 review a forecast
        that says nothing about the day in question is unknown (so daylight), not
        dark. The fixture used to describe the 7th alone.
        """
        return {
            "_dawn_times": {
                "2026-09-07": plugin._london_localise(datetime(2026, 9, 7, 8, 0)),
                "2026-09-08": plugin._london_localise(datetime(2026, 9, 8, 8, 0)),
            },
            "_hourly_p50_today": {
                "2026-09-07 08:00:00": 500,
                "2026-09-07 13:00:00": 5000,
                "2026-09-07 19:00:00": 520,
                "2026-09-07 20:00:00": 0,
            },
            "_hourly_p50_tomorrow": {
                "2026-09-08 08:00:00": 500,
                "2026-09-08 13:00:00": 5000,
                "2026-09-08 19:00:00": 520,
                "2026-09-08 20:00:00": 0,
            },
        }

    def _mk(self, pv_w, home_w, daytime=True, prev_sub=None, prev_cap=-1):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.modbus = MagicMock()
        p.logger = MagicMock()
        p.latest_inverter_data = {"pvPowerWatts": pv_w, "homePowerWatts": home_w}
        p.latest_forecast_data = self.solar_day_forecast()
        p.pluginPrefs = {"inverterMaxKw": "10.0", "maxExportKw": "4.0"}
        # vpp_is_daytime is deliberately set to the OPPOSITE of the clock: nothing
        # may read it any more, and a test that agreed with it could not tell.
        p.store = {"export_active": True, "vpp_is_daytime": not daytime,
                   "vpp_export_submode": prev_sub, "vpp_bank_charge_cap_w": prev_cap}
        p._trigger_event = lambda *a, **k: None
        p._now = self.NOON if daytime else self.MIDNIGHT
        return p

    def _charge_cap_writes(self, p):
        return [c.args[0] for c in p.modbus.set_charge_limit.call_args_list]

    def test_high_pv_picks_bank_and_caps_charge(self):
        """Daytime, surplus 8952 >> 4000 -> bank: mode 0x02, charge cap = surplus-target."""
        p = self._mk(pv_w=9630, home_w=678)        # surplus 8952
        p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_submode"], "bank")
        p.modbus.set_self_consumption.assert_called_once()
        self.assertEqual(p.store["vpp_bank_charge_cap_w"], 8952 - self.TARGET_W)
        self.assertIn(8952 - self.TARGET_W, self._charge_cap_writes(p))
        p.modbus.daytime_export.assert_not_called()
        p.modbus.night_export.assert_not_called()

    def test_low_pv_daytime_picks_discharge_0x05(self):
        """Daytime, surplus 1200 < 4000 -> discharge via daytime_export (mode 0x05)."""
        p = self._mk(pv_w=2000, home_w=800)        # surplus 1200
        p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_submode"], "discharge")
        p.modbus.daytime_export.assert_called_once()
        p.modbus.set_self_consumption.assert_not_called()

    def test_dark_window_always_discharge_0x06(self):
        """Dark window -> discharge via night_export (mode 0x06) regardless of PV."""
        p = self._mk(pv_w=0, home_w=600, daytime=False)
        p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_submode"], "discharge")
        p.modbus.night_export.assert_called_once()
        p.modbus.daytime_export.assert_not_called()

    def test_bank_entry_charge_cap_is_surplus_minus_target(self):
        """At the bank entry threshold (surplus = target+HYST) cap = surplus-target, >= 0."""
        p = self._mk(pv_w=4500, home_w=100)        # surplus 4400 = target+HYST -> bank
        p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_submode"], "bank")
        self.assertGreaterEqual(p.store["vpp_bank_charge_cap_w"], 0)
        self.assertEqual(p.store["vpp_bank_charge_cap_w"], 400)

    def test_inband_no_prior_mode_defaults_discharge(self):
        """In the [target, target+HYST) band with no prior sub-mode, default to
        discharge so the export is guaranteed (don't gamble on self-consumption)."""
        p = self._mk(pv_w=4300, home_w=100)        # surplus 4200, prev None
        p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_submode"], "discharge")

    def test_hysteresis_holds_submode_in_band(self):
        """In the +/-400W band around target, keep the previous sub-mode (no flap)."""
        # surplus 4100 is within [3600, 4400]; was discharging -> stays discharge
        p = self._mk(pv_w=4900, home_w=800, prev_sub="discharge")   # surplus 4100
        p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_submode"], "discharge")
        # same surplus but previously banking -> stays bank
        p2 = self._mk(pv_w=4900, home_w=800, prev_sub="bank", prev_cap=100)
        p2._drive_vpp_export(p2._now)
        self.assertEqual(p2.store["vpp_export_submode"], "bank")

    def test_bank_drops_to_discharge_below_target(self):
        """Latched in bank but surplus fell below target -> discharge, so the
        battery tops the export up (guarantee). Was the <=target-HYST gap."""
        p = self._mk(pv_w=4400, home_w=700, prev_sub="bank", prev_cap=0)   # surplus 3700 < 4000
        p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_submode"], "discharge")
        p.modbus.daytime_export.assert_called_once()

    def test_bank_cap_deadband_no_rewrite(self):
        """Already banking with a near-identical cap -> no fresh charge-limit write."""
        # surplus 5000 -> cap 1000; prev cap 1100 (within 300 deadband) -> no write
        p = self._mk(pv_w=5800, home_w=800, prev_sub="bank", prev_cap=1100)
        p._drive_vpp_export(p._now)
        p.modbus.set_self_consumption.assert_not_called()   # no sub-mode change
        self.assertEqual(len(self._charge_cap_writes(p)), 0)


class TestVppDriverField(unittest.TestCase):
    """_vpp_driver — judged from the LIVE mode register, not from our own intent
    flag. The old field mirrored store["export_active"], so it reported what we
    meant to do rather than what the inverter was doing."""

    def _p(self, **store):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = store
        return p

    def test_idle_when_not_exporting(self):
        self.assertEqual(self._p(export_active=False)._vpp_driver(0x06), "idle")

    def test_self_when_register_matches_what_we_wrote(self):
        p = self._p(export_active=True, vpp_export_mode=0x06)
        self.assertEqual(p._vpp_driver(0x06), "self")

    def test_external_when_register_holds_a_mode_we_did_not_write(self):
        """The whole point of the field: something else moved 40031."""
        p = self._p(export_active=True, vpp_export_mode=0x06)
        self.assertEqual(p._vpp_driver(0x02), "external")

    def test_unverified_when_the_modbus_read_failed(self):
        """A failed read must NOT read as agreement — absent is not a match."""
        p = self._p(export_active=True, vpp_export_mode=0x06)
        self.assertEqual(p._vpp_driver(None), "self (unverified)")

    def test_unverified_before_any_mode_has_been_written(self):
        p = self._p(export_active=True)
        self.assertEqual(p._vpp_driver(0x06), "self (unverified)")


class TestVppBankCapVerify(unittest.TestCase):
    """_verify_ems_registers maintains the bank sub-mode's charge cap during an
    active window. In bank (0x02) the cap IS the export mechanism — drift up to
    inverter max sends the surplus to the battery instead of the grid, and the
    mode register still reads a perfectly correct 0x02, so nothing else notices."""

    def _p(self, submode, expected_cap, actual_cap, mode=0x02, daytime=False,
           actual_dis=10000):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.modbus      = MagicMock()
        p.pluginPrefs = {"inverterMaxKw": "10.0", "batteryHealthCutoff": "1.0"}
        p.store = {
            "vpp_state":              plugin.VPP_ACTIVE,
            "export_active":          True,
            "vpp_export_mode":        mode,
            "vpp_export_submode":     submode,
            "vpp_bank_charge_cap_w":  expected_cap,
            "vpp_is_daytime":         daytime,
        }
        p.modbus.connected                          = True
        p.modbus.read_ems_mode.return_value         = mode
        p.modbus.read_charge_limit.return_value     = actual_cap
        p.modbus.read_discharge_limit.return_value  = actual_dis
        p.modbus.read_discharge_cutoff.return_value = 1.0     # matches the health floor
        p.modbus.read_charge_cutoff.return_value    = 100.0   # no import backstop raised
        return p

    def test_drifted_cap_is_reasserted(self):
        p = self._p("bank", expected_cap=1200, actual_cap=10000)
        p._verify_ems_registers()
        p.modbus.set_charge_limit.assert_called_once()
        self.assertEqual(p.modbus.set_charge_limit.call_args.args[0], 1200)

    def test_cap_within_deadband_is_left_alone(self):
        p = self._p("bank", expected_cap=1200, actual_cap=1350)   # 150 < 300
        p._verify_ems_registers()
        p.modbus.set_charge_limit.assert_not_called()

    def test_discharge_submode_healthy_registers_untouched(self):
        """Healthy discharge-mode registers get NO writes. This test used to be
        named ..._limits_untouched and asserted the verify loop NEVER touched
        the discharge sub-mode's limits — i.e. it pinned the v5.57.0 GAP as if
        it were the contract. The 10-Apr-2026 rule was about a FOREIGN cap (the
        solar-overflow one) being written over a window; re-asserting the
        registers the drive itself wrote is the opposite of that."""
        p = self._p("discharge", expected_cap=-1, actual_cap=0, mode=0x06,
                    daytime=False, actual_dis=10000)
        p._verify_ems_registers()
        p.modbus.set_charge_limit.assert_not_called()
        p.modbus.set_discharge_limit.assert_not_called()

    def test_discharge_drifted_discharge_limit_reasserted(self):
        """A stale low discharge cap throttles the paid export for the rest of
        the window; the verify docstring has promised inv-max during export
        since v5.16 while the ACTIVE branch skipped it."""
        p = self._p("discharge", expected_cap=-1, actual_cap=0, mode=0x06,
                    actual_dis=4000)
        p._verify_ems_registers()
        p.modbus.set_discharge_limit.assert_called_once()
        self.assertEqual(p.modbus.set_discharge_limit.call_args.args[0], 10000)

    def test_daytime_discharge_open_charge_cap_reasserted(self):
        """The v5.29.0 failure: in 0x05 an OPEN charge limit banks high PV into
        the battery instead of exporting it — mode register reads correct, so
        only this check can see it."""
        p = self._p("discharge", expected_cap=-1, actual_cap=10000, mode=0x05,
                    daytime=True)
        p._verify_ems_registers()
        p.modbus.set_charge_limit.assert_called_once()
        self.assertEqual(p.modbus.set_charge_limit.call_args.args[0], 0)

    def test_dark_discharge_never_pins_the_charge_cap(self):
        """Dark windows never wrote charge=0 (PV is zero, the register is
        irrelevant), so verify must not invent that expectation."""
        p = self._p("discharge", expected_cap=-1, actual_cap=10000, mode=0x06,
                    daytime=False)
        p._verify_ems_registers()
        p.modbus.set_charge_limit.assert_not_called()

    def test_discharge_unread_limits_not_treated_as_agreement(self):
        p = self._p("discharge", expected_cap=-1, actual_cap=None, mode=0x05,
                    daytime=True, actual_dis=None)
        p._verify_ems_registers()
        p.modbus.set_charge_limit.assert_not_called()
        p.modbus.set_discharge_limit.assert_not_called()

    def test_unread_cap_is_not_treated_as_agreement(self):
        p = self._p("bank", expected_cap=1200, actual_cap=None)
        p._verify_ems_registers()
        p.modbus.set_charge_limit.assert_not_called()


class TestVppDirectionGuard(unittest.TestCase):
    """_apply_vpp_event refuses to drive a non-export event (v5.57.0).

    Everything downstream of the announce self-drives an EXPORT — pre-charge,
    raised cutoff, night/daytime_export for the window. Axle's API carries
    import_export and has only ever sent "export", but nothing checked it: an
    IMPORT event would have been announced, pre-charged and then driven as a
    full 4 kW export THROUGH the very window the grid wants energy in. Flagged
    "noted only" at v5.28.0 and open ever since."""

    def _p(self, state=None):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.modbus = MagicMock()
        p.store  = {"vpp_state": state or plugin.VPP_IDLE}
        p.latest_inverter_data   = {}
        p._vpp_transition        = MagicMock()
        p._trigger_event         = MagicMock()
        p._write_vpp_event_header = MagicMock()
        p._update_vpp_device     = MagicMock()
        p._start_vpp_precharge   = MagicMock()
        p._end_vpp_export        = MagicMock()
        p._log_vpp_snapshot      = MagicMock()
        p._set_vpp_discharge_cutoff = MagicMock()
        p._event_is_daytime      = MagicMock(return_value=False)
        p._restore_discharge_cutoff = MagicMock()
        return p

    @staticmethod
    def _event(direction, hours_ahead=2.0):
        start = datetime.now(timezone.utc) + timedelta(hours=hours_ahead)
        return {
            "start_time":    start,
            "end_time":      start + timedelta(hours=1),
            "import_export": direction,
            "duration_hrs":  1.0,
        }

    def test_export_event_announces(self):
        p = self._p()
        p._apply_vpp_event(self._event("export"))
        p._vpp_transition.assert_called_once_with(plugin.VPP_ANNOUNCED)
        self.assertIn("vpp_event", p.store)

    def test_import_event_is_never_announced(self):
        """The finding itself: pre-fix this announced and would have driven."""
        p = self._p()
        p._apply_vpp_event(self._event("import"))
        p._vpp_transition.assert_not_called()
        self.assertNotIn("vpp_event", p.store)

    def test_import_warning_is_latched_per_event(self):
        p  = self._p()
        ev = self._event("import")
        p._apply_vpp_event(ev)
        latch = p.store.get("vpp_direction_warned")
        self.assertEqual(latch, str(ev["start_time"]))
        p._apply_vpp_event(ev)          # second poll: still refused, latch stable
        p._vpp_transition.assert_not_called()
        self.assertEqual(p.store.get("vpp_direction_warned"), latch)

    def test_missing_direction_defaults_to_export(self):
        """Axle omitting the field must not strand real events — the client has
        always defaulted it to export, and so does the guard."""
        p  = self._p()
        ev = self._event("export")
        del ev["import_export"]
        p._apply_vpp_event(ev)
        p._vpp_transition.assert_called_once_with(plugin.VPP_ANNOUNCED)

    def test_import_event_mid_announced_stands_down(self):
        """An announced export window that Axle then republishes as import is a
        cancellation — the None branch's teardown must run."""
        p = self._p(state=plugin.VPP_ANNOUNCED)
        p.store["export_active"] = False
        p._apply_vpp_event(self._event("import", hours_ahead=0.4))
        p._restore_discharge_cutoff.assert_called_once()
        p._vpp_transition.assert_called_once_with(plugin.VPP_IDLE)


class TestVppExportModePersistence(unittest.TestCase):
    """vpp_export_mode survives a restart (v5.57.0).

    Verify runs BEFORE the act step, so the first tick after a mid-window
    restart used the store default 0x06 and "corrected" a daytime window's
    0x02/0x05 register to it — one spurious mode write per restart, each
    costing a real mode-switch settle (~26 s, measured 15-Jun-2026)."""

    def _saved_payload(self, store):
        import json as _json
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {}
        p.store       = store
        p._state_lock = threading.RLock()
        p._save_home_profile = MagicMock()
        path = os.path.join(_tmpdirs.mkdtemp(), "accumulators.json")
        p._save_accumulators_locked(path)
        with open(path, encoding="utf-8") as fh:
            return _json.load(fh)

    @staticmethod
    def _base_store(**extra):
        store = {
            "pv_daily_kwh": 1.0, "grid_import_daily_kwh": 0.0,
            "grid_export_daily_kwh": 2.0, "home_daily_kwh": 3.0,
            "peak_soc": 90.0, "min_soc": 40.0, "today_date": "2026-08-05",
            "pv_lifetime_start_kwh": 100.0, "import_lifetime_start_kwh": 10.0,
            "export_lifetime_start_kwh": 20.0,
        }
        store.update(extra)
        return store

    def test_export_mode_is_saved(self):
        payload = self._saved_payload(self._base_store(
            vpp_state=plugin.VPP_ACTIVE,
            vpp_event={"start_time": datetime(2026, 8, 5, 11, 0, tzinfo=timezone.utc),
                       "end_time":   datetime(2026, 8, 5, 12, 0, tzinfo=timezone.utc)},
            vpp_export_mode=0x05,
        ))
        self.assertEqual(payload.get("vpp_export_mode"), 0x05)

    def test_export_mode_is_restored(self):
        import json as _json
        tmp = _tmpdirs.mkdtemp()
        start = datetime(2026, 8, 5, 11, 0, tzinfo=timezone.utc)
        data = {
            "vpp_state": plugin.VPP_ACTIVE,
            "vpp_event": plugin._serialise_vpp_event(
                {"start_time": start, "end_time": start + timedelta(hours=1)}),
            "vpp_export_mode": 0x05,
        }
        with open(os.path.join(tmp, "accumulators.json"), "w", encoding="utf-8") as fh:
            _json.dump(data, fh)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger        = MagicMock()
        p.pluginPrefs   = {}
        p.store         = {}
        p._get_data_dir = lambda: tmp
        p._load_accumulators()
        self.assertEqual(p.store.get("vpp_export_mode"), 0x05)
        self.assertEqual(p.store.get("vpp_state"), plugin.VPP_ACTIVE)

    def test_pre_557_file_leaves_the_default(self):
        """An accumulators file from before the key existed must not plant 0."""
        import json as _json
        tmp = _tmpdirs.mkdtemp()
        start = datetime(2026, 8, 5, 11, 0, tzinfo=timezone.utc)
        data = {
            "vpp_state": plugin.VPP_ACTIVE,
            "vpp_event": plugin._serialise_vpp_event(
                {"start_time": start, "end_time": start + timedelta(hours=1)}),
        }
        with open(os.path.join(tmp, "accumulators.json"), "w", encoding="utf-8") as fh:
            _json.dump(data, fh)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger        = MagicMock()
        p.pluginPrefs   = {}
        p.store         = {}
        p._get_data_dir = lambda: tmp
        p._load_accumulators()
        self.assertNotIn("vpp_export_mode", p.store)


class TestDailyEventFlagPersistence(unittest.TestCase):
    """A restart after VPP dispatch must not erase it from the daily history."""

    def test_save_persists_completed_event_flags(self):
        payload = TestVppExportModePersistence()._saved_payload(
            TestVppExportModePersistence._base_store(
                had_vpp_today=True, had_import_today=True))
        for key in ("had_vpp_today", "had_import_today"):
            self.assertIs(payload[key], True)

    def _restored(self, day, flags):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "accumulators.json"), "w", encoding="utf-8") as f:
                json.dump({"today_date": day, **flags}, f)
            p = plugin.Plugin.__new__(plugin.Plugin)
            p.logger = MagicMock()
            p.pluginPrefs = {}
            p.store = {}
            p._get_data_dir = lambda: tmp
            with patch.object(plugin, "_local_today_str", return_value="2026-09-08"):
                p._load_accumulators()
            return p.store

    def test_same_day_restores_completed_vpp(self):
        self.assertIs(self._restored("2026-09-08", {"had_vpp_today": True})["had_vpp_today"], True)

    def test_an_older_day_does_not_mark_today(self):
        self.assertNotIn("had_vpp_today", self._restored("2026-09-06", {"had_vpp_today": True}))

    def test_yesterday_is_restored_as_yesterday(self):
        """CONTRACT CHANGED 02-10-2026 (review of 5.131.1): a file from the day
        just ended is restored AS that day, so the first tick's midnight task
        records it and then clears the flags for today. Skipping it lost the
        ended day's row entirely."""
        store = self._restored("2026-09-07", {"had_vpp_today": True})
        self.assertEqual(store["today_date"], "2026-09-07")
        self.assertIs(store["had_vpp_today"], True)

    def test_old_file_without_flags_defaults_to_false(self):
        self.assertIs(self._restored("2026-09-08", {})["had_vpp_today"], False)


class TestVppMidnightAnchor(unittest.TestCase):
    """_vpp_export_anchor_after_midnight — a window spanning midnight keeps its
    export delta across the daily counter reset. Latent since v5.28.0: the
    counter zeroes at midnight, so (total - start) went NEGATIVE and the
    settlement figure was logged, JSONL'd, state-written and Pushover'd as
    e.g. "-3.90 kWh exported"."""

    def test_rebase_arithmetic(self):
        # Window started with the day's counter at 3.0; by midnight it read 7.5.
        self.assertAlmostEqual(
            plugin._vpp_export_anchor_after_midnight(3.0, 7.5), -4.5)

    def test_delta_is_continuous_across_the_rollover(self):
        old_start, pre_total = 3.0, 7.5     # 4.5 kWh banked before midnight
        anchor = plugin._vpp_export_anchor_after_midnight(old_start, pre_total)
        for after_midnight in (0.0, 0.7, 1.2):
            self.assertAlmostEqual(
                after_midnight - anchor,
                (pre_total - old_start) + after_midnight)

    def test_never_negative_for_a_real_window(self):
        anchor = plugin._vpp_export_anchor_after_midnight(3.0, 7.5)
        self.assertGreaterEqual(0.0 - anchor, 0.0)


class TestVppPvStatus(unittest.TestCase):
    """The summariser's PV verdict. `min_pv_w > 100` alone made every DARK window
    report "PV collapsed" — an alarm about the sun having set. Live case
    05-Aug-2026: a 21:00-22:00 BST window, 45 snapshots at 0 W, a clean 4.23 kWh
    export, and a Pushover saying PV had collapsed."""

    @staticmethod
    def _verdict(daytime, min_pv_w):
        """Mirror of the summariser's decision, exercised directly."""
        if not daytime:
            return "n/a (dark window)", True
        if min_pv_w > 100:
            return "ran", True
        return "curtailed", False

    def test_dark_window_is_not_an_alarm(self):
        status, ok = self._verdict(daytime=False, min_pv_w=0)
        self.assertEqual(status, "n/a (dark window)")
        self.assertTrue(ok)

    def test_daytime_pv_running_is_fine(self):
        self.assertEqual(self._verdict(True, 1450), ("ran", True))

    def test_daytime_pv_pinned_at_zero_is_the_real_fault(self):
        """The 15-Jun-2026 mode-0x06 curtailment this check exists to catch."""
        self.assertEqual(self._verdict(True, 0), ("curtailed", False))


class TestLondonTimeHelpers(unittest.TestCase):
    """plugin.py's local-time helpers, after the v5.55.3 sweep finally reached it.

    Every one of these used to be a hand-rolled `import pytz` with an
    `except: carry on in UTC` fallback — an answer an hour wrong for the eight
    months of BST, with nothing logged."""

    def test_london_now_is_aware(self):
        self.assertIsNotNone(plugin._london_now().tzinfo)

    def test_bst_conversion_is_applied(self):
        """August: London is UTC+1. A silent-UTC fallback returns 12:00."""
        dt = datetime(2026, 8, 5, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(plugin._local_time(dt), "13:00")

    def test_gmt_conversion_is_applied(self):
        """January: London is UTC. Guards against a fixed +1 'fix'."""
        dt = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(plugin._local_time(dt), "12:00")

    def test_naive_localise_is_not_lmt(self):
        """Attaching a pytz zone with a bare replace() yields LMT, -00:01 for
        London. The shared helper picks the right call for the library in use."""
        aware = plugin._london_localise(datetime(2026, 8, 5, 12, 0))
        self.assertEqual(aware.utcoffset(), timedelta(hours=1))

    def test_today_str_matches_the_london_date(self):
        self.assertEqual(plugin._local_today_str(),
                         plugin._london_now().strftime("%Y-%m-%d"))


class TestWholeHouseCard(unittest.TestCase):
    """Plugin._wh_card_from_row — turns a cost-settled daily_history row into the
    dashboard card dict (v5.31.0). Pure/static, so no Indigo instance needed."""

    SETTLED = {
        "date": "2026-06-20", "cost_settled": True,
        "elec_unit_cost_gbp": 0.02, "elec_standing_gbp": 0.62,
        "gas_unit_cost_gbp": 0.53, "gas_standing_gbp": 0.29,
        "whole_house_bill_gbp": 1.45, "export_revenue_gbp": 4.42,
        "wh_net_gbp": 2.97, "covered": True,
    }

    def test_sums_and_passthrough(self):
        c = plugin.Plugin._wh_card_from_row(self.SETTLED)
        self.assertEqual(c["electric_gbp"], 0.64)     # 0.02 + 0.62
        self.assertEqual(c["gas_gbp"], 0.82)          # 0.53 + 0.29
        # The saved 1.45 was added up from unrounded parts. The parts on show
        # make 1.46, so that is the bill.
        self.assertEqual(c["bill_gbp"], 1.46)
        self.assertEqual(c["export_gbp"], 4.42)
        self.assertEqual(c["net_gbp"], 2.96)
        self.assertTrue(c["covered"])
        self.assertFalse(c["provisional"])
        self.assertFalse(c["gas_estimated"])

    def test_unsettled_row_returns_none(self):
        self.assertIsNone(plugin.Plugin._wh_card_from_row(
            {"date": "2026-06-21", "grid_export_kwh": 5.0}))

    def test_none_row_returns_none(self):
        self.assertIsNone(plugin.Plugin._wh_card_from_row(None))


# ---- Helpers for the settle / summary tests (build Plugin without __init__) ----
class _FakeOcto:
    # Models a gas-having user (a real OctopusAPI always exposes these attributes;
    # the settle / summary code keys "does this user have gas" off the gas meter id).
    gas_mprn   = "g-mprn"
    gas_serial = "g-serial"

    def __init__(self, fin="default", gas="default", slots=48, gas_mprn="g-mprn",
                 gas_serial="g-serial"):
        self._fin = {
            "elec":   {"standing_p": 61.51824, "unit_p": 23.478},
            "gas":    {"unit_p": 6.58413, "standing_p": 29.06169},
            "export": {"unit_p": 12.0}, "balance_gbp": 392.39,
        } if fin == "default" else fin
        self._slots = slots
        # v5.46.0: a real get_gas_kwh_for_date carries `complete` (full-day coverage).
        self._gas = ({"m3": 0.716, "kwh": 8.03, "slots": slots, "complete": True}
                     if gas == "default" else gas)
        self.gas_mprn   = gas_mprn
        self.gas_serial = gas_serial

    def get_account_financials(self, force=False):
        return self._fin

    def get_import_kwh_for_date(self, d):
        return {"kwh": 0.066, "slots": self._slots}

    def get_gas_kwh_for_date(self, d):
        return self._gas


def _mk_plugin(tmp, octo, store=None):
    p = plugin.Plugin.__new__(plugin.Plugin)
    p.octopus = octo
    p.data_dir = tmp
    p.logger = MagicMock()
    p.store = store if store is not None else {}
    p._state_lock = threading.RLock()   # v5.45.0: stages lock their merges
    return p


def _london_today():
    """Today in Europe/London, via the module under test.

    Was a private pytz copy with a `except ImportError: return the UTC date`
    fallback — a test helper that quietly disagreed with the module for one hour
    every night in BST, and on a pytz-less runner disagreed all summer. Use the
    module's own helper so the test cannot pass against a basis production never
    uses.
    """
    return plugin._london_today()


class TestSettleWholeHouseCosts(unittest.TestCase):
    """_settle_whole_house_costs — the money-bearing settle (plugin.py)."""

    def _run(self, rows, octo=None):
        import json, shutil, os as _os
        tmp = _tmpdirs.mkdtemp()
        try:
            with open(_os.path.join(tmp, "daily_history.json"), "w", encoding="utf-8") as f:
                json.dump(rows, f)
            _mk_plugin(tmp, octo or _FakeOcto())._settle_whole_house_costs()
            with open(_os.path.join(tmp, "daily_history.json"), encoding="utf-8") as f:
                return {r["date"]: r for r in json.load(f)}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _yesterday(self):
        from datetime import timedelta
        return (_london_today() - timedelta(days=1)).strftime("%Y-%m-%d")

    def test_settles_and_computes_bill(self):
        d1 = self._yesterday()
        r = self._run([{"date": d1, "rate_today_p": 23.478,
                        "export_rate_p": 12.0, "grid_export_kwh": 36.0}])[d1]
        self.assertTrue(r["cost_settled"])
        # 0.066*23.478/100 + 61.518/100 + 8.03*6.58413/100 + 29.062/100 ~= 1.45
        self.assertAlmostEqual(r["whole_house_bill_gbp"], 1.45, delta=0.02)
        self.assertAlmostEqual(r["export_revenue_gbp"], 4.32, delta=0.01)
        self.assertTrue(r["covered"])

    def test_per_day_rates_preferred_over_ledger(self):
        d1 = self._yesterday()
        r = self._run([{"date": d1, "rate_today_p": 23.478, "export_rate_p": 12.0,
                        "grid_export_kwh": 10.0, "elec_standing_p_day": 50.0,
                        "gas_unit_p_day": 6.0, "gas_standing_p_day": 25.0}])[d1]
        self.assertEqual(r["elec_standing_gbp"], 0.50)   # not the ledger's 0.62
        self.assertEqual(r["gas_standing_gbp"], 0.25)    # not the ledger's 0.29

    def test_gas_unsettled_not_frozen(self):
        d1 = self._yesterday()
        octo = _FakeOcto(gas={"m3": None, "kwh": None, "slots": 0, "complete": False})
        r = self._run([{"date": d1, "rate_today_p": 23.478, "grid_export_kwh": 10.0}], octo)[d1]
        self.assertFalse(r.get("cost_settled", False))

    def test_gas_partial_day_not_frozen(self):
        # THE 03-07-2026 BUG: gas had settled PARTIALLY (a single 00:00-00:30
        # slot, 0.003 m3) — presence-gating froze 1 Jul at £0.00 gas forever.
        # A kWh that is present but with complete=False must NOT settle.
        d1 = self._yesterday()
        octo = _FakeOcto(gas={"m3": 0.003, "kwh": 0.034, "slots": 1, "complete": False})
        r = self._run([{"date": d1, "rate_today_p": 23.478, "grid_export_kwh": 10.0}], octo)[d1]
        self.assertFalse(r.get("cost_settled", False))

    def test_gas_daily_read_meter_settles(self):
        # A daily-read meter's ONE reading spans the whole day → complete=True
        # even at slots=1; it must still settle (the reason presence-gating
        # replaced slot-gating in the first place).
        d1 = self._yesterday()
        octo = _FakeOcto(gas={"m3": 0.716, "kwh": 8.03, "slots": 1, "complete": True})
        r = self._run([{"date": d1, "rate_today_p": 23.478,
                        "export_rate_p": 12.0, "grid_export_kwh": 10.0}], octo)[d1]
        self.assertTrue(r["cost_settled"])
        self.assertAlmostEqual(r["gas_unit_cost_gbp"], 0.53, delta=0.01)

    def test_no_ledger_skips(self):
        d1 = self._yesterday()
        r = self._run([{"date": d1, "rate_today_p": 23.478, "grid_export_kwh": 10.0}],
                      _FakeOcto(fin=None))[d1]
        self.assertFalse(r.get("cost_settled", False))

    def test_partial_day_not_frozen(self):
        # Octopus has only the first hour of the day (2 of 48 half-hour slots) —
        # must NOT freeze a near-zero bill (the 21-Jun-2026 premature-settle bug).
        d1 = self._yesterday()
        r = self._run([{"date": d1, "rate_today_p": 23.478, "grid_export_kwh": 10.0}],
                      _FakeOcto(slots=2))[d1]
        self.assertFalse(r.get("cost_settled", False))

    def test_daily_granularity_gas_settles(self):
        # A daily-read gas meter reports ONE reading (slots=1) while electricity is the
        # complete-day signal (48 slots). The day MUST still settle — gating gas on 46
        # slots would strand daily-read meters on an estimate forever (H2).
        d1 = self._yesterday()
        octo = _FakeOcto(gas={"m3": 2.5, "kwh": 28.0, "slots": 1, "complete": True})  # import keeps 48 slots
        r = self._run([{"date": d1, "rate_today_p": 23.478, "grid_export_kwh": 10.0}], octo)[d1]
        self.assertTrue(r["cost_settled"])
        self.assertGreater(r["gas_unit_cost_gbp"], 0.0)

    def test_no_gas_meter_settles_on_electricity(self):
        # A user with no gas meter settles on electricity alone (gas component = 0),
        # rather than the day never settling because gas data is absent.
        d1 = self._yesterday()
        octo = _FakeOcto(gas_mprn="", gas_serial="",
                         gas={"m3": None, "kwh": None, "slots": 0})
        r = self._run([{"date": d1, "rate_today_p": 23.478, "grid_export_kwh": 10.0}], octo)[d1]
        self.assertTrue(r["cost_settled"])
        self.assertEqual(r["gas_unit_cost_gbp"], 0.0)
        self.assertEqual(r["gas_standing_gbp"], 0.0)

    def test_complete_day_freezes(self):
        d1 = self._yesterday()
        r = self._run([{"date": d1, "rate_today_p": 23.478, "grid_export_kwh": 10.0}],
                      _FakeOcto(slots=48))[d1]
        self.assertTrue(r["cost_settled"])


class TestWholeHouseSummary(unittest.TestCase):
    """_whole_house_summary — the /api/status block."""

    def _summary(self, rows, store=None):
        import json, shutil, os as _os
        tmp = _tmpdirs.mkdtemp()
        try:
            with open(_os.path.join(tmp, "daily_history.json"), "w", encoding="utf-8") as f:
                json.dump(rows, f)
            p = _mk_plugin(tmp, _FakeOcto(),
                           store or {"grid_import_daily_kwh": 0.05, "grid_export_daily_kwh": 20.0})
            return p._whole_house_summary(import_rate_p=23.478, export_rate_p=12.0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _settled_row(self, date, bill, exp, covered):
        return {"date": date, "month": date[:7], "cost_settled": True,
                "whole_house_bill_gbp": bill, "export_revenue_gbp": exp,
                "wh_net_gbp": round(exp - bill, 2), "covered": covered, "gas_kwh": 8.0,
                "elec_unit_cost_gbp": 0.02, "elec_standing_gbp": round(bill - 0.84, 2),
                "gas_unit_cost_gbp": 0.53, "gas_standing_gbp": 0.29}

    def test_today_provisional_balance_and_yesterday(self):
        from datetime import timedelta
        d1 = (_london_today() - timedelta(days=1)).strftime("%Y-%m-%d")
        out = self._summary([self._settled_row(d1, 1.45, 4.42, True)])
        self.assertEqual(out["balance_gbp"], 392.39)
        self.assertIsNotNone(out["today"])
        self.assertTrue(out["today"]["provisional"])
        self.assertTrue(out["today"]["gas_estimated"])        # estimated from the settled row
        self.assertIsNotNone(out["yesterday"])
        self.assertEqual(out["yesterday"]["bill_gbp"], 1.45)
        self.assertFalse(out["yesterday"]["provisional"])

    def test_month_aggregation_and_self_funded(self):
        from datetime import timedelta
        t = _london_today(); mp = t.strftime("%Y-%m")
        raw = [self._settled_row((t - timedelta(days=k)).strftime("%Y-%m-%d"),
                                 1.40, (3.0 if k != 2 else 0.50), k != 2) for k in range(0, 3)]
        out = self._summary(raw)
        this_month = [r for r in raw if r["date"][:7] == mp]
        self.assertEqual(out["month"]["bill_gbp"], round(sum(r["whole_house_bill_gbp"] for r in this_month), 2))
        self.assertEqual(out["month"]["export_gbp"], round(sum(r["export_revenue_gbp"] for r in this_month), 2))
        self.assertEqual(out["month"]["in_credit"], out["month"]["export_gbp"] >= out["month"]["bill_gbp"])
        self.assertEqual(out["self_funded"]["covered_days"], sum(1 for r in this_month if r["covered"]))
        self.assertEqual(out["self_funded"]["settled_days"], len(this_month))
        self.assertEqual(len(out["series30"]), 3)   # series30 is all settled, month-agnostic

    def test_empty_history_safe(self):
        out = self._summary([])
        self.assertIsNone(out["yesterday"])
        self.assertIsNone(out["day_before"])
        self.assertIsNone(out["month"])
        self.assertEqual(out["series30"], [])
        self.assertEqual(out["balance_gbp"], 392.39)

    def test_day_before(self):
        from datetime import timedelta
        d2 = (_london_today() - timedelta(days=2)).strftime("%Y-%m-%d")
        out = self._summary([self._settled_row(d2, 1.30, 3.00, True)])
        self.assertEqual(out["day_before_date"], d2)
        self.assertIsNotNone(out["day_before"])
        self.assertEqual(out["day_before"]["bill_gbp"], 1.30)
        self.assertFalse(out["day_before"]["provisional"])

    def test_yesterday_provisional_when_unsettled(self):
        # Row exists (written at midnight) but Octopus hasn't settled it yet —
        # show a provisional card from Sigen import/export, not a blank.
        from datetime import timedelta
        y = (_london_today() - timedelta(days=1)).strftime("%Y-%m-%d")
        out = self._summary([{"date": y, "month": y[:7], "grid_import_kwh": 0.07,
                              "grid_export_kwh": 36.0, "rate_today_p": 23.478,
                              "export_rate_p": 12.0}])
        c = out["yesterday"]
        self.assertIsNotNone(c)                       # not blank
        self.assertTrue(c["provisional"])
        self.assertEqual(c["electric_standing_gbp"], 0.62)   # ledger standing
        self.assertAlmostEqual(c["export_gbp"], 4.32, delta=0.01)  # 36 kWh x 12p


class TestWholeHouseEdges(unittest.TestCase):
    """covered== boundary and _wh_card_from_row partial-row coalescing."""

    def _settle(self, rows, octo):
        import json, shutil, os as _os
        tmp = _tmpdirs.mkdtemp()
        try:
            with open(_os.path.join(tmp, "daily_history.json"), "w", encoding="utf-8") as f:
                json.dump(rows, f)
            _mk_plugin(tmp, octo)._settle_whole_house_costs()
            with open(_os.path.join(tmp, "daily_history.json"), encoding="utf-8") as f:
                return {r["date"]: r for r in json.load(f)}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _yest(self):
        from datetime import timedelta
        return (_london_today() - timedelta(days=1)).strftime("%Y-%m-%d")

    def test_covered_boundary_zero_equals(self):
        d1 = self._yest()
        zero = {"elec": {"standing_p": 0.0, "unit_p": 0.0},
                "gas": {"unit_p": 0.0, "standing_p": 0.0},
                "export": {"unit_p": 12.0}, "balance_gbp": 0.0}
        octo = _FakeOcto(fin=zero, gas={"m3": 0.0, "kwh": 0.0, "slots": 48, "complete": True})
        r = self._settle([{"date": d1, "rate_today_p": 0.0,
                           "export_rate_p": 12.0, "grid_export_kwh": 0.0}], octo)[d1]
        self.assertEqual(r["whole_house_bill_gbp"], 0.0)
        self.assertEqual(r["export_revenue_gbp"], 0.0)
        self.assertTrue(r["covered"])          # export 0 >= bill 0 (the boundary)

    def test_not_covered_when_short(self):
        d1 = self._yest()
        r = self._settle([{"date": d1, "rate_today_p": 23.478,
                           "export_rate_p": 12.0, "grid_export_kwh": 1.0}], _FakeOcto())[d1]
        self.assertFalse(r["covered"])         # ~£0.12 export vs ~£1.45 bill

    def test_partial_settled_row_coalesces(self):
        c = plugin.Plugin._wh_card_from_row({"cost_settled": True})
        self.assertEqual(c["electric_gbp"], 0.0)   # `or 0.0` coalescing
        self.assertEqual(c["gas_gbp"], 0.0)
        self.assertIsNone(c["bill_gbp"])           # missing passthrough stays None


class TestPowerCutExportLockoutSocFloor(unittest.TestCase):
    """v5.34.0: the post-cut export lockout is held only while SOC < floor, so a
    near-full battery still exports (protects solar from being clipped at 100%)."""

    def test_no_window_never_suppresses(self):
        # Outside the lockout window export is free regardless of SOC.
        self.assertFalse(plugin._export_locked_out(False, 10.0, 85.0))
        self.assertFalse(plugin._export_locked_out(False, None, 85.0))

    def test_in_window_below_floor_suppresses(self):
        self.assertTrue(plugin._export_locked_out(True, 84.9, 85.0))
        self.assertTrue(plugin._export_locked_out(True, 50.0, 85.0))

    def test_in_window_at_or_above_floor_allows(self):
        # The case CliveS hit: 92% battery in the window must still export.
        self.assertFalse(plugin._export_locked_out(True, 85.0, 85.0))
        self.assertFalse(plugin._export_locked_out(True, 92.0, 85.0))

    def test_unknown_soc_fails_safe(self):
        # An unknown SOC inside the window must NOT fail-open.
        self.assertTrue(plugin._export_locked_out(True, None, 85.0))

    def test_default_floor_is_85(self):
        self.assertEqual(plugin.POWER_CUT_LOCKOUT_SOC_FLOOR, 85.0)


class TestLockoutSocFloorPref(unittest.TestCase):
    """v5.35.0: the SOC floor is configurable (powerCutLockoutSocFloor), guarded."""

    class _Stub:
        def __init__(self, prefs):
            self.pluginPrefs = prefs

    def _floor(self, prefs):
        return plugin.Plugin._power_cut_lockout_soc_floor(self._Stub(prefs))

    def test_blank_uses_default(self):
        self.assertEqual(self._floor({}), plugin.POWER_CUT_LOCKOUT_SOC_FLOOR)

    def test_pref_overrides(self):
        self.assertEqual(self._floor({"powerCutLockoutSocFloor": "70"}), 70.0)

    def test_garbage_falls_back(self):
        self.assertEqual(self._floor({"powerCutLockoutSocFloor": "abc"}),
                         plugin.POWER_CUT_LOCKOUT_SOC_FLOOR)


class TestLockoutMinSocPref(unittest.TestCase):
    """v5.50.0: the solar-refill release floor is configurable, guarded."""

    class _Stub:
        def __init__(self, prefs):
            self.pluginPrefs = prefs

    def _min(self, prefs):
        return plugin.Plugin._power_cut_lockout_min_soc(self._Stub(prefs))

    def test_blank_uses_default(self):
        self.assertEqual(self._min({}), plugin.POWER_CUT_LOCKOUT_MIN_SOC_PCT)

    def test_pref_overrides(self):
        self.assertEqual(self._min({"powerCutLockoutMinSocPct": "40"}), 40.0)

    def test_garbage_falls_back(self):
        self.assertEqual(self._min({"powerCutLockoutMinSocPct": ""}),
                         plugin.POWER_CUT_LOCKOUT_MIN_SOC_PCT)


class TestSolarRefillReleasesLockout(unittest.TestCase):
    """v5.50.0: the second, strictly-additional lockout release — today's own solar
    refills the reserve, so holding export off banks nothing and only risks clipping.

    Anchored on the 20-Jul-2026 incident: a 109-second grid blip at 05:25 armed the
    lockout at SOC 75.6%, and the flat 85% floor held export off until 07:36. Those
    ~3.3 kWh were exportable under the 4 kW DNO cap at the time, and banking them
    instead cost the afternoon headroom that would have absorbed the above-cap peak.
    """

    # 85% of the 35.04 kWh pack — the default floor expressed in kWh.
    FLOOR_KWH = 0.85 * 35.04

    def _release(self, **kw):
        args = dict(is_daytime=True, soc_pct=80.0, min_soc_pct=50.0,
                    battery_kwh=28.0, floor_kwh=self.FLOOR_KWH,
                    remaining_solar_kwh=40.0, home_to_dusk_kwh=10.0)
        args.update(kw)
        return plugin._solar_refill_releases_lockout(**args)

    # ── The incident itself ────────────────────────────────────────────────
    def test_incident_0736_already_at_floor(self):
        # Logged live: Battery 29.8 kWh | Solar remaining 53.0 | Home to dusk 12.7.
        self.assertTrue(self._release(soc_pct=85.0, battery_kwh=29.8,
                                      remaining_solar_kwh=53.0,
                                      home_to_dusk_kwh=12.7))

    def test_incident_backed_up_to_first_light_releases(self):
        # The point of the change: at SOC 75.6% (26.5 kWh) the same day's forecast
        # already covers the 3.3 kWh gap many times over, so export should resume
        # at the first daytime tick rather than at 07:36.
        self.assertTrue(self._release(soc_pct=75.6, battery_kwh=26.5,
                                      remaining_solar_kwh=53.0,
                                      home_to_dusk_kwh=12.7))

    # ── Fail-safe directions (all must HOLD the lockout) ───────────────────
    def test_night_holds(self):
        # No solar to come -> the flat SOC floor must govern on its own.
        self.assertFalse(self._release(is_daytime=False, remaining_solar_kwh=0.0,
                                       home_to_dusk_kwh=0.0))

    def test_unknown_soc_holds(self):
        self.assertFalse(self._release(soc_pct=None))

    def test_below_min_soc_holds_despite_perfect_forecast(self):
        # A nearly-empty battery is not a resilience reserve, however bright it is.
        self.assertFalse(self._release(soc_pct=49.9, battery_kwh=17.5,
                                       remaining_solar_kwh=60.0,
                                       home_to_dusk_kwh=10.0))

    def test_dull_winter_day_holds(self):
        # 4 kWh of solar left against 6 kWh of house load -> no surplus at all.
        self.assertFalse(self._release(soc_pct=60.0, battery_kwh=21.0,
                                       remaining_solar_kwh=4.0,
                                       home_to_dusk_kwh=6.0))

    def test_house_load_exceeding_solar_clamps_to_zero(self):
        # Negative surplus must not sneak through as a large negative number.
        self.assertFalse(self._release(soc_pct=60.0, battery_kwh=21.0,
                                       remaining_solar_kwh=2.0,
                                       home_to_dusk_kwh=30.0))

    # ── Boundaries ─────────────────────────────────────────────────────────
    def test_min_soc_boundary_is_inclusive(self):
        self.assertTrue(self._release(soc_pct=50.0, battery_kwh=17.5,
                                      remaining_solar_kwh=60.0,
                                      home_to_dusk_kwh=10.0))

    def test_margin_boundary_exact_release(self):
        # needed = 4.0 kWh, margin 1.25 -> requires exactly 5.0 kWh of surplus.
        battery = self.FLOOR_KWH - 4.0
        self.assertTrue(self._release(battery_kwh=battery,
                                      remaining_solar_kwh=15.0,
                                      home_to_dusk_kwh=10.0))

    def test_margin_boundary_just_short_holds(self):
        battery = self.FLOOR_KWH - 4.0
        self.assertFalse(self._release(battery_kwh=battery,
                                       remaining_solar_kwh=14.99,
                                       home_to_dusk_kwh=10.0))

    def test_at_floor_short_circuits_true(self):
        # Nothing left to bank -> release regardless of the forecast.
        self.assertTrue(self._release(battery_kwh=self.FLOOR_KWH,
                                      remaining_solar_kwh=0.0,
                                      home_to_dusk_kwh=0.0))

    def test_kwh_formulation_is_satisfiable_at_default_floor(self):
        # Regression guard on the design note: an SOC-space formulation
        # (projected_dusk_pct >= floor_pct * margin) is unsatisfiable at the
        # defaults, because 85 * 1.25 = 106 > 100. The kWh form must not be.
        self.assertTrue(self._release(soc_pct=51.0, battery_kwh=17.9,
                                      remaining_solar_kwh=45.0,
                                      home_to_dusk_kwh=8.0))

    def test_defaults(self):
        self.assertEqual(plugin.POWER_CUT_LOCKOUT_MIN_SOC_PCT, 50.0)
        self.assertEqual(plugin.POWER_CUT_LOCKOUT_REFILL_MARGIN, 1.25)


class TestResolveExportLockout(unittest.TestCase):
    """_resolve_export_lockout — the post-power-cut export lockout WRAPPER (the pure
    core _export_locked_out is tested separately). Window is time-based; suppression
    requires export enabled AND SOC below the floor; the cleared-event fires once on
    real window expiry; a corrupt powerRestoredTime fails closed-then-clears."""

    def _mk(self, export_enabled=True, restored_minutes_ago=None,
            powerRestoredTime=None, prev_suppressed=False, prev_lockout=False,
            soc_floor="85"):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.pluginPrefs = {"exportEnabled": export_enabled,
                         "powerCutLockoutSocFloor": soc_floor}
        if powerRestoredTime is not None:
            p.pluginPrefs["powerRestoredTime"] = powerRestoredTime
        elif restored_minutes_ago is not None:
            prt = datetime.now(timezone.utc) - timedelta(minutes=restored_minutes_ago)
            p.pluginPrefs["powerRestoredTime"] = prt.isoformat()
        else:
            p.pluginPrefs["powerRestoredTime"] = ""
        p.store = {"power_cut_export_suppressed": prev_suppressed,
                   "power_cut_lockout_active": prev_lockout}
        p._events = []
        p._trigger_event = lambda name: p._events.append(name)
        return p

    def test_within_window_low_soc_suppresses_export(self):
        # Restored 60 min ago (window 4h), SOC 50 < 85 floor -> export held off.
        p = self._mk(restored_minutes_ago=60)
        self.assertFalse(p._resolve_export_lockout(50.0))
        self.assertTrue(p.store["power_cut_export_suppressed"])
        self.assertTrue(p.store["power_cut_lockout_active"])

    def test_within_window_high_soc_allows_export(self):
        # SOC 90 >= 85 floor -> export resumes mid-window to protect solar.
        p = self._mk(restored_minutes_ago=60, prev_suppressed=True)
        self.assertTrue(p._resolve_export_lockout(90.0))
        self.assertFalse(p.store["power_cut_export_suppressed"])

    def test_within_window_unknown_soc_fails_safe(self):
        # Unknown SOC must fail safe (suppress), never fail-open.
        p = self._mk(restored_minutes_ago=60)
        self.assertFalse(p._resolve_export_lockout(None))
        self.assertTrue(p.store["power_cut_export_suppressed"])

    def test_window_expiry_fires_cleared_event_once(self):
        # Restored 5h ago (> 4h window) with the lockout previously active.
        p = self._mk(restored_minutes_ago=300, prev_lockout=True)
        self.assertTrue(p._resolve_export_lockout(50.0))   # window expired -> export ok
        self.assertFalse(p.store["power_cut_lockout_active"])
        self.assertEqual(p._events.count("powerCutLockoutCleared"), 1)

    def test_corrupt_restored_time_clears_and_resumes(self):
        # A garbage pluginPrefs value must clear itself and NOT hold export off.
        p = self._mk(powerRestoredTime="not-a-timestamp")
        self.assertTrue(p._resolve_export_lockout(50.0))
        self.assertEqual(p.pluginPrefs["powerRestoredTime"], "")

    def test_naive_restored_time_promoted_to_utc_not_cleared(self):
        # A hand-edited NAIVE isoformat timestamp must be promoted to UTC and
        # still enforce the lockout window — not treated as corrupt and cleared.
        # (Was previously only pseudo-covered by a stdlib-only test.)
        prt = (datetime.now(timezone.utc) - timedelta(minutes=60)).replace(tzinfo=None)
        p = self._mk(powerRestoredTime=prt.isoformat())
        self.assertFalse(p._resolve_export_lockout(50.0))   # inside 4h window
        self.assertTrue(p.store["power_cut_export_suppressed"])
        self.assertEqual(p.pluginPrefs["powerRestoredTime"], prt.isoformat())

    def test_export_disabled_short_circuits(self):
        # Export disabled by pref -> always False, and nothing suppressed spuriously.
        p = self._mk(export_enabled=False, restored_minutes_ago=60)
        self.assertFalse(p._resolve_export_lockout(50.0))
        self.assertFalse(p.store["power_cut_export_suppressed"])

    def test_soc_exactly_at_floor_allows_export(self):
        # 85 is NOT below the 85 floor -> export allowed (boundary).
        p = self._mk(restored_minutes_ago=60)
        self.assertTrue(p._resolve_export_lockout(85.0))

    # ── v5.50.0 solar-refill release, through the wrapper ──────────────────
    @staticmethod
    def _balance(is_daytime=True, battery_kwh=26.5,
                 remaining_solar_kwh=53.0, remaining_home_to_dusk_kwh=12.7):
        return types.SimpleNamespace(
            is_daytime=is_daytime, battery_kwh=battery_kwh,
            remaining_solar_kwh=remaining_solar_kwh,
            remaining_home_to_dusk_kwh=remaining_home_to_dusk_kwh,
        )

    def test_balance_none_reproduces_pre_5_50_behaviour(self):
        # Every pre-5.50 caller omitted `balance` — that path must be unchanged.
        p = self._mk(restored_minutes_ago=60)
        self.assertFalse(p._resolve_export_lockout(75.6))
        self.assertTrue(p.store["power_cut_export_suppressed"])

    def test_solar_refill_releases_below_the_soc_floor(self):
        # The 20-Jul-2026 incident: SOC 75.6% is below the 85% floor, but the day's
        # own solar refills the reserve, so export resumes instead of banking kWh
        # that the sun was going to deliver anyway.
        p = self._mk(restored_minutes_ago=60, prev_suppressed=True)
        self.assertTrue(p._resolve_export_lockout(75.6, self._balance()))
        self.assertFalse(p.store["power_cut_export_suppressed"])
        self.assertTrue(p.store["power_cut_solar_release"])

    def test_solar_refill_does_not_release_at_night(self):
        p = self._mk(restored_minutes_ago=60)
        bal = self._balance(is_daytime=False, remaining_solar_kwh=0.0,
                            remaining_home_to_dusk_kwh=0.0)
        self.assertFalse(p._resolve_export_lockout(75.6, bal))
        self.assertTrue(p.store["power_cut_export_suppressed"])
        self.assertFalse(p.store["power_cut_solar_release"])

    def test_solar_release_flag_clears_outside_the_window(self):
        # Window expired -> not a "release", just normal operation.
        p = self._mk(restored_minutes_ago=300)
        self.assertTrue(p._resolve_export_lockout(75.6, self._balance()))
        self.assertFalse(p.store["power_cut_solar_release"])

    def test_release_log_survives_unknown_soc(self):
        # export_enabled=False makes suppressed False regardless of SOC, so the
        # one-shot log can be reached with soc_val=None. It must not raise.
        p = self._mk(export_enabled=False, restored_minutes_ago=60,
                     prev_suppressed=True)
        self.assertFalse(p._resolve_export_lockout(None))
        self.assertFalse(p.store["power_cut_export_suppressed"])


class TestDisengageToSafeBaseline(unittest.TestCase):
    """_disengage_to_safe_baseline — pause/sleep must release a raised discharge-cutoff
    floor (flood-prev / storm / VPP) to the health floor and clear the raised-floor
    flags, or the battery stays hardware-locked above that SOC and forces grid import."""

    def _mk(self, vpp_state="idle", connected=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.modbus = MagicMock()
        p.modbus.connected = connected
        p.pluginPrefs = {"batteryHealthCutoff": "1"}
        p.store = {"vpp_state": vpp_state, "vpp_event": None, "vpp_active": False,
                   "vpp_cutoff_raised": True, "flood_prev_target_soc": 30.0,
                   "import_active": True, "export_active": True}
        p._events = []
        p._trigger_event = lambda name: p._events.append(name)
        # v5.43: _set_flood_prev_target persists via _save_accumulators (crash-
        # safe copy) — stub it, this minimal harness has no data_dir/logger.
        p._save_accumulators = lambda: None
        return p

    def test_resets_cutoff_to_health_floor_and_clears_flags(self):
        p = self._mk()
        p._disengage_to_safe_baseline("Pause")
        p.modbus.set_discharge_cutoff.assert_called_with(1.0)
        self.assertFalse(p.store["vpp_cutoff_raised"])
        self.assertIsNone(p.store["flood_prev_target_soc"])
        self.assertEqual(p.pluginPrefs["floodPrevTargetSoc"], "")
        self.assertFalse(p.store["import_active"])
        self.assertFalse(p.store["export_active"])

    def test_modbus_offline_still_clears_flags(self):
        # No modbus write possible, but the raised-floor flags must still clear so the
        # next online evaluate re-asserts the health floor.
        p = self._mk(connected=False)
        p._disengage_to_safe_baseline("Pause")
        p.modbus.set_discharge_cutoff.assert_not_called()
        self.assertFalse(p.store["vpp_cutoff_raised"])
        self.assertIsNone(p.store["flood_prev_target_soc"])


class TestUpdateInverterDevice(unittest.TestCase):
    """_update_inverter_device — the String->Number telemetry write path. Numeric
    states must be written as real numbers (so Indigo history charts them), gridOnline
    must derive 1/0 from the grid status, and categorical states stay strings."""

    def _run(self, data):
        p = plugin.Plugin.__new__(plugin.Plugin)
        dev = MagicMock()
        p._find_device = lambda which: dev
        p.store = {"pv_daily_kwh": 3.4, "grid_import_daily_kwh": 0.02,
                   "grid_export_daily_kwh": 2.6, "home_daily_kwh": 7.9}
        p._update_inverter_device(data)
        states = dev.updateStatesOnServer.call_args[0][0]
        return {s["key"]: s for s in states}, dev

    def test_numeric_states_written_as_numbers(self):
        st, _ = self._run({"batterySoc": 58.8, "gridPowerWatts": 2,
                           "gridStatus": "On-grid"})
        self.assertIsInstance(st["batterySoc"]["value"], float)   # number, not str
        self.assertEqual(st["batterySoc"]["value"], 58.8)
        self.assertIsInstance(st["gridPowerWatts"]["value"], int)
        # categorical stays a string
        self.assertIsInstance(st["gridStatus"]["value"], str)

    def test_grid_online_on_grid_is_1(self):
        st, _ = self._run({"gridStatus": "On-grid"})
        self.assertEqual(st["gridOnline"]["value"], 1)

    def test_grid_online_off_grid_is_0(self):
        st, _ = self._run({"gridStatus": "Off-grid (auto)"})
        self.assertEqual(st["gridOnline"]["value"], 0)

    def test_grid_online_unknown_is_1(self):
        # An unmapped "Unknown (N)" read must NOT chart a false power cut.
        st, _ = self._run({"gridStatus": "Unknown (9)"})
        self.assertEqual(st["gridOnline"]["value"], 1)

    def test_the_inverters_own_use_is_never_an_old_one(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        dev = MagicMock()
        p._find_device, p.store = lambda which: dev, {}

        def wrote(states, data):
            dev.states = states
            p._update_inverter_device(data)
            return {s["key"]: s["value"] for s in dev.updateStatesOnServer.call_args[0][0]}
        has = {"inverterLossWatts": 5}
        self.assertEqual(wrote(has, {"inverterLossWatts": 172})["inverterLossWatts"], 172)
        self.assertEqual(wrote(has, {"inverterLossWatts": 0})["inverterLossWatts"], 0)
        self.assertEqual(wrote(has, {"homePowerWatts": 900})["inverterLossWatts"], -1)
        self.assertNotIn("inverterLossWatts", wrote({}, {"inverterLossWatts": 172}))   # not on the device yet

    def test_no_device_is_safe(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p._find_device = lambda which: None
        p._update_inverter_device({"batterySoc": 50.0})   # must not raise


class TestVppOverlapHours(unittest.TestCase):
    """_vpp_overlap_hours — pro-rates a VPP event across local dates (feeds the
    flood-prevention refill capacity). A midnight-spanning event must split correctly."""

    def test_event_within_one_day(self):
        d = datetime(2026, 6, 26, 0, 0)
        s = datetime(2026, 6, 26, 18, 0)
        e = datetime(2026, 6, 26, 19, 30)
        self.assertAlmostEqual(plugin.Plugin._vpp_overlap_hours(s, e, d.date()), 1.5)

    def test_event_spanning_midnight_splits(self):
        s = datetime(2026, 6, 26, 22, 0)
        e = datetime(2026, 6, 27, 1, 0)      # 3h total, 22:00->01:00
        d1 = plugin.Plugin._vpp_overlap_hours(s, e, datetime(2026, 6, 26).date())
        d2 = plugin.Plugin._vpp_overlap_hours(s, e, datetime(2026, 6, 27).date())
        self.assertAlmostEqual(d1, 2.0)      # 22:00-24:00
        self.assertAlmostEqual(d2, 1.0)      # 00:00-01:00
        self.assertAlmostEqual(d1 + d2, 3.0)

    def test_no_overlap_is_zero(self):
        s = datetime(2026, 6, 26, 18, 0)
        e = datetime(2026, 6, 26, 19, 0)
        self.assertEqual(plugin.Plugin._vpp_overlap_hours(s, e, datetime(2026, 6, 28).date()), 0.0)


class TestDriveVppExportStartLatch(unittest.TestCase):
    """The first _drive_vpp_export tick (export_active False) must latch export_active
    True and fire the exportStarted trigger — the existing TestDriveVppExport always
    pre-sets export_active=True so that path was never exercised."""

    def test_first_drive_latches_and_fires_exportStarted(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.modbus = MagicMock()
        p.logger = MagicMock()
        p.latest_inverter_data = {"pvPowerWatts": 9630, "homePowerWatts": 678}
        p.latest_forecast_data = TestDriveVppExport.solar_day_forecast()
        p.pluginPrefs = {"inverterMaxKw": "10.0", "maxExportKw": "4.0"}
        p.store = {"export_active": False, "vpp_is_daytime": True,
                   "vpp_export_submode": None, "vpp_bank_charge_cap_w": -1}
        fired = []
        p._trigger_event = lambda name: fired.append(name)
        p._drive_vpp_export(TestDriveVppExport.NOON)
        self.assertTrue(p.store["export_active"])
        self.assertIn("exportStarted", fired)


class TestStormExportRelease(unittest.TestCase):
    """_apply_storm_override suppresses export ONLY while SOC is below the release
    point (default 85%, never below the active reserve target). At/above it the
    reserve is banked, so export is left enabled and the dawn floor still applies."""

    def _mk(self, level, prefs=None):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.pluginPrefs = prefs or {}
        p.store = {
            "storm_level": level,
            "storm_override_logged_level": None,
            "storm_export_suppressed": False,
        }
        p.logger = MagicMock()
        return p

    def _snap(self, dawn=10.0):
        return types.SimpleNamespace(dawn_target_pct=dawn, export_enabled=True)

    def test_no_storm_leaves_export_untouched(self):
        p = self._mk("none")
        s = self._snap()
        p._apply_storm_override(s, 40.0)
        self.assertTrue(s.export_enabled)
        self.assertFalse(p.store["storm_export_suppressed"])

    def test_yellow_below_release_suppresses(self):
        p = self._mk("yellow")
        s = self._snap()
        p._apply_storm_override(s, 40.0)          # 40 < 85 release
        self.assertFalse(s.export_enabled)         # export held off
        self.assertTrue(p.store["storm_export_suppressed"])
        self.assertGreaterEqual(s.dawn_target_pct, plugin.STORM_SOC_YELLOW)

    def test_yellow_at_release_allows_export_but_keeps_floor(self):
        p = self._mk("yellow")
        s = self._snap()
        p._apply_storm_override(s, 90.0)          # 90 >= 85 release
        self.assertTrue(s.export_enabled)          # export re-enabled
        self.assertFalse(p.store["storm_export_suppressed"])
        # Resilience floor still applies above the release point.
        self.assertGreaterEqual(s.dawn_target_pct, plugin.STORM_SOC_YELLOW)

    def test_storm_reserve_is_flat_50_all_levels(self):
        # CliveS 26-Jun: all storm levels reserve a FLAT 50% (amber/red no longer 80),
        # and the storm floor is never raised above 50 — so no grid charge above 50%.
        self.assertEqual(plugin.STORM_SOC_YELLOW, 50.0)
        self.assertEqual(plugin.STORM_SOC_AMBER, 50.0)
        for level in ("yellow", "amber", "red"):
            p = self._mk(level)
            s = self._snap(dawn=10.0)
            p._apply_storm_override(s, 30.0)
            self.assertEqual(s.dawn_target_pct, 50.0)   # raised to the 50% reserve, never above

    def test_amber_above_release_allows_export(self):
        p = self._mk("amber")
        s = self._snap()
        p._apply_storm_override(s, 90.0)
        self.assertTrue(s.export_enabled)
        self.assertFalse(p.store["storm_export_suppressed"])

    def test_release_pct_pref_honoured(self):
        p = self._mk("yellow", prefs={"stormExportReleasePct": "92"})
        s = self._snap()
        p._apply_storm_override(s, 88.0)          # 88 < 92 -> suppressed
        self.assertFalse(s.export_enabled)
        s2 = self._snap()
        p._apply_storm_override(s2, 95.0)         # 95 >= 92 -> allowed
        self.assertTrue(s2.export_enabled)

    def test_release_pref_cannot_drop_below_reserve(self):
        # A misconfigured low release (40) must not let export resume below the 50% reserve.
        p = self._mk("amber", prefs={"stormExportReleasePct": "40"})
        s = self._snap()
        p._apply_storm_override(s, 45.0)          # release = max(40, 50) = 50; 45 < 50 -> suppressed
        self.assertFalse(s.export_enabled)
        s2 = self._snap()
        p._apply_storm_override(s2, 55.0)         # 55 >= 50 -> allowed
        self.assertTrue(s2.export_enabled)

    def test_the_power_cut_message_names_the_level_export_really_waits_for(self):
        """5.154.3: _storm_release_now_pct is worked out again for the message, so it is
        held here to the level at which _apply_storm_override lets export go."""
        for level in ("yellow", "amber", "red"):
            for pref in ("", "85", "92", "40", "rubbish"):
                p = self._mk(level, prefs={"stormExportReleasePct": pref})
                said = p._storm_release_now_pct()
                for soc, sold in ((said - 0.1, False), (said, True)):
                    snap = self._snap()
                    p._apply_storm_override(snap, soc)
                    self.assertEqual(snap.export_enabled, sold, (level, pref, soc))
        for level in ("none", "clear", "", None):
            self.assertIsNone(self._mk(level)._storm_release_now_pct())

    def test_bad_soc_fails_safe_to_suppressed(self):
        p = self._mk("red")
        s = self._snap()
        p._apply_storm_override(s, None)          # unknown SOC -> keep export off
        self.assertFalse(s.export_enabled)
        self.assertTrue(p.store["storm_export_suppressed"])

    def test_storm_never_lowers_higher_existing_floor(self):
        # A higher pre-existing floor (e.g. a 60% winter buffer set by
        # _apply_seasonal) must survive the max() — a storm can only RAISE the
        # dawn target, never lower it to the 50% storm reserve.
        p = self._mk("yellow")
        s = self._snap(dawn=60.0)
        p._apply_storm_override(s, 30.0)
        self.assertEqual(s.dawn_target_pct, 60.0)

    def test_storm_end_clears_suppression_flag(self):
        # When the storm ends, a previously-set suppression flag must reset —
        # export must not stay reported (or held) suppressed after the warning
        # clears.
        p = self._mk("none")
        p.store["storm_export_suppressed"] = True
        s = self._snap()
        p._apply_storm_override(s, 40.0)
        self.assertFalse(p.store["storm_export_suppressed"])
        self.assertTrue(s.export_enabled)


class TestWriteCostVariables(unittest.TestCase):
    """_write_cost_variables (v5.41) — republishes the orphaned Octopus cost/rate
    variables from the Kraken ledger + the live economics (single source)."""

    def _run(self, fin="default", econ=None):
        import shutil, types as _types
        tmp = _tmpdirs.mkdtemp()
        try:
            p = _mk_plugin(tmp, _FakeOcto(fin=fin))
            p._ensure_var = lambda name, fid: name          # use the var NAME as its id
            # v5.43: the writer reads the minimal _cost_vars_economics helper
            # (whole_house + periods only), not the full dashboard payload.
            p._cost_vars_economics = lambda: (econ or {})
            writes = {}
            # The harness mocks indigo.variables (plural) but not indigo.variable
            # (singular, what the writer uses) — install a capturing stand-in.
            had = hasattr(plugin.indigo, "variable")
            orig = getattr(plugin.indigo, "variable", None)
            plugin.indigo.variable = _types.SimpleNamespace(
                updateValue=lambda vid, val: writes.__setitem__(vid, val))
            try:
                p._write_cost_variables(0)
            finally:
                if had:
                    plugin.indigo.variable = orig
                else:
                    delattr(plugin.indigo, "variable")
            return writes
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_publishes_bill_exact_rates_and_costs(self):
        econ = {"whole_house": {"today": {"electric_gbp": 0.62, "gas_gbp": 0.80,
                                          "export_gbp": 1.45, "bill_gbp": 1.42}},
                "periods": {"month": {"import_total_gbp": 0.48, "export_total_gbp": 86.22}}}
        w = self._run(econ=econ)
        self.assertEqual(w["elec_unit_rate_p"], "23.4780")        # live Tracker rate, not stale
        self.assertEqual(w["elec_standing_charge_p"], "61.5182")
        self.assertEqual(w["gas_unit_rate_p"], "6.5841")
        self.assertEqual(w["gas_standing_charge_p"], "29.0617")
        self.assertEqual(w["export_rate_p"], "12.0000")
        self.assertEqual(w["export_rate"], "12.0000")             # legacy name the digest reads
        self.assertEqual(w["account_balance_gbp"], "392.39")
        self.assertEqual(w["elec_today_cost_gbp"], "0.62")
        self.assertEqual(w["gas_today_cost_gbp"], "0.80")
        self.assertEqual(w["export_today_revenue_gbp"], "1.45")
        self.assertEqual(w["combined_today_actual_gbp"], "1.42")
        self.assertEqual(w["elec_month_cost_gbp"], "0.48")
        self.assertEqual(w["export_month_revenue_gbp"], "86.22")

    def test_no_financials_is_graceful(self):
        # Kraken down + no economics → no writes, no crash, nothing blanked.
        self.assertEqual(self._run(fin=None, econ=None), {})

    def test_costs_published_even_if_ledger_down(self):
        w = self._run(fin=None, econ={"whole_house": {"today": {"electric_gbp": 0.62}}})
        self.assertNotIn("elec_unit_rate_p", w)                   # no rate without the ledger
        self.assertEqual(w["elec_today_cost_gbp"], "0.62")        # economics still published

    def test_month_vars_zero_when_no_rows_yet(self):
        # 1st of the month before any daily_history row exists: days==0 means
        # the month genuinely starts at zero — previously the write was
        # skipped and the CLOSED month's totals showed all day (v5.43).
        w = self._run(econ={"periods": {"month": {"days": 0,
                                                  "import_total_gbp": None,
                                                  "export_total_gbp": None}}})
        self.assertEqual(w["elec_month_cost_gbp"], "0.00")
        self.assertEqual(w["export_month_revenue_gbp"], "0.00")

    def test_month_cost_prefers_whole_house_basis(self):
        # Settled rows carry unit+standing — the month figure uses that basis
        # (matching elec_today_cost_gbp) over the unit-only aggregate.
        w = self._run(econ={"periods": {"month": {"days": 5,
                                                  "import_total_gbp": 0.48,
                                                  "elec_whole_house_total_gbp": 3.62,
                                                  "export_total_gbp": 40.0}}})
        self.assertEqual(w["elec_month_cost_gbp"], "3.62")


class TestWriteEnergySummaryVariables(unittest.TestCase):
    """_write_energy_summary_variables — the ~30-min writer of the sigen_*
    variables, including the self-sufficiency KPI formula. Previously only its
    _write_cost_variables callee was covered."""

    def _run(self, store):
        import shutil, types as _types
        tmp = _tmpdirs.mkdtemp()
        try:
            p = _mk_plugin(tmp, None, store=store)
            p._ensure_var           = lambda name, fid: name
            p._sigenergy_folder_id  = lambda: 0
            p._write_cost_variables = lambda folder_id: None   # covered separately
            p.latest_decision       = None
            writes = {}
            had  = hasattr(plugin.indigo, "variable")
            orig = getattr(plugin.indigo, "variable", None)
            plugin.indigo.variable = _types.SimpleNamespace(
                updateValue=lambda vid, val: writes.__setitem__(vid, val))
            try:
                p._write_energy_summary_variables()
            finally:
                if had:
                    plugin.indigo.variable = orig
                else:
                    delattr(plugin.indigo, "variable")
            return writes
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_normal_day_self_sufficiency(self):
        w = self._run({"pv_daily_kwh": 41.24, "grid_import_daily_kwh": 0.05,
                       "home_daily_kwh": 7.9, "grid_export_daily_kwh": 20.0,
                       "peak_soc": 94.4, "min_soc": 67.6})
        # (1 - 0.05/7.9) * 100 = 99.4 (rounded 1dp)
        self.assertEqual(w["sigen_today_self_suff_pct"], "99.4")
        self.assertEqual(w["sigen_today_pv_kwh"], "41.24")

    def test_zero_home_load_is_100pct(self):
        # Nothing was needed from the grid on a zero-load day — 100%, matching
        # the dashboard computation (was 0.0 here, an inconsistency).
        w = self._run({"home_daily_kwh": 0.0, "grid_import_daily_kwh": 0.0})
        self.assertEqual(w["sigen_today_self_suff_pct"], "100.0")

    def test_import_exceeding_home_clamps_to_zero(self):
        w = self._run({"home_daily_kwh": 1.0, "grid_import_daily_kwh": 5.0})
        self.assertEqual(w["sigen_today_self_suff_pct"], "0.0")

    def test_every_value_written_is_str(self):
        w = self._run({"pv_daily_kwh": 1.5, "grid_import_daily_kwh": 0.1,
                       "home_daily_kwh": 3.0})
        for name, value in w.items():
            self.assertIsInstance(value, str, name)

    def test_one_failing_write_does_not_abort_the_rest(self):
        import shutil, types as _types
        tmp = _tmpdirs.mkdtemp()
        try:
            p = _mk_plugin(tmp, None, store={"home_daily_kwh": 3.0})
            p._ensure_var           = lambda name, fid: name
            p._sigenergy_folder_id  = lambda: 0
            p._write_cost_variables = lambda folder_id: None
            p.latest_decision       = None
            writes = {}

            def _upd(vid, val):
                if vid == "sigen_today_pv_kwh":
                    raise RuntimeError("boom")
                writes[vid] = val
            had  = hasattr(plugin.indigo, "variable")
            orig = getattr(plugin.indigo, "variable", None)
            plugin.indigo.variable = _types.SimpleNamespace(updateValue=_upd)
            try:
                p._write_energy_summary_variables()
            finally:
                if had:
                    plugin.indigo.variable = orig
                else:
                    delattr(plugin.indigo, "variable")
            self.assertIn("sigen_today_self_suff_pct", writes)   # later writes still ran
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestVppRestartPersistence(unittest.TestCase):
    """v5.48.0 — an in-progress Axle VPP window must survive a plugin restart.

    Covers the three pure helpers behind _rehydrate_vpp_state: the serialise /
    deserialise round-trip (JSON-safe, DST-safe, tz-aware UTC) and the
    resume/ended/idle decision that drives whether a restart re-enters the window
    without the Axle API or cleans up a window that closed during downtime.
    """

    def _event(self, start, end):
        return {
            "start_time":            start,
            "end_time":              end,
            "import_export":         "export",
            "duration_hrs":          (end - start).total_seconds() / 3600.0,
            "forecast_dispatch_kwh": 5.5,
            "estimated_revenue_p":   550.0,
            "raw":                   {"anything": "dropped on serialise"},
        }

    # ---- serialise / deserialise round-trip ----
    def test_roundtrip_preserves_utc_instant(self):
        start = datetime(2026, 7, 6, 18, 0, tzinfo=timezone.utc)
        end   = datetime(2026, 7, 6, 19, 30, tzinfo=timezone.utc)
        ser   = plugin._serialise_vpp_event(self._event(start, end))
        # JSON-safe: datetimes are strings, and the raw blob is dropped.
        self.assertIsInstance(ser["start_time"], str)
        self.assertNotIn("raw", ser)
        import json
        json.dumps(ser)   # must not raise
        back = plugin._deserialise_vpp_event(ser)
        self.assertEqual(back["start_time"], start)
        self.assertEqual(back["end_time"], end)
        self.assertEqual(back["import_export"], "export")
        self.assertAlmostEqual(back["duration_hrs"], 1.5, places=6)
        self.assertEqual(back["forecast_dispatch_kwh"], 5.5)

    def test_deserialise_normalises_offset_to_utc(self):
        # A BST (+01:00) window must come back as the same UTC instant — the DST
        # trap that shifted Predbat's notifications an hour can't occur here.
        ser  = {"start_time": "2026-07-06T19:00:00+01:00",
                "end_time":   "2026-07-06T20:00:00+01:00"}
        back = plugin._deserialise_vpp_event(ser)
        self.assertEqual(back["start_time"],
                         datetime(2026, 7, 6, 18, 0, tzinfo=timezone.utc))
        self.assertEqual(back["start_time"].tzinfo, timezone.utc)

    def test_deserialise_rejects_corrupt_payload(self):
        self.assertIsNone(plugin._deserialise_vpp_event(None))
        self.assertIsNone(plugin._deserialise_vpp_event({}))
        self.assertIsNone(plugin._deserialise_vpp_event({"start_time": "not-a-date",
                                                         "end_time": "also-bad"}))

    def test_serialise_none_event(self):
        self.assertIsNone(plugin._serialise_vpp_event(None))

    # ---- resume / ended / idle decision ----
    def test_decision_resume_while_window_open(self):
        start = datetime(2026, 7, 6, 18, 0, tzinfo=timezone.utc)
        end   = datetime(2026, 7, 6, 19, 30, tzinfo=timezone.utc)
        now   = datetime(2026, 7, 6, 18, 45, tzinfo=timezone.utc)   # mid-window
        self.assertEqual(
            plugin._vpp_resume_decision(plugin.VPP_ACTIVE, self._event(start, end), now),
            "resume")

    def test_decision_ended_past_tail(self):
        start = datetime(2026, 7, 6, 18, 0, tzinfo=timezone.utc)
        end   = datetime(2026, 7, 6, 19, 30, tzinfo=timezone.utc)
        now   = datetime(2026, 7, 6, 19, 40, tzinfo=timezone.utc)   # past end + 2min tail
        self.assertEqual(
            plugin._vpp_resume_decision(plugin.VPP_ACTIVE, self._event(start, end), now),
            "ended")

    def test_decision_resume_within_tail(self):
        start = datetime(2026, 7, 6, 18, 0, tzinfo=timezone.utc)
        end   = datetime(2026, 7, 6, 19, 30, tzinfo=timezone.utc)
        now   = datetime(2026, 7, 6, 19, 31, tzinfo=timezone.utc)   # inside the +2min tail
        self.assertEqual(
            plugin._vpp_resume_decision(plugin.VPP_ACTIVE, self._event(start, end), now),
            "resume")

    def test_decision_resume_across_midnight(self):
        # A window that spans midnight must resume when the restart lands after
        # 00:00 — the reason the persisted state is restored regardless of day.
        start = datetime(2026, 7, 6, 23, 30, tzinfo=timezone.utc)
        end   = datetime(2026, 7, 7, 0, 30, tzinfo=timezone.utc)
        now   = datetime(2026, 7, 7, 0, 5, tzinfo=timezone.utc)
        self.assertEqual(
            plugin._vpp_resume_decision(plugin.VPP_PRE_CHARGING, self._event(start, end), now),
            "resume")

    def test_decision_idle_when_state_idle(self):
        start = datetime(2026, 7, 6, 18, 0, tzinfo=timezone.utc)
        end   = datetime(2026, 7, 6, 19, 30, tzinfo=timezone.utc)
        now   = datetime(2026, 7, 6, 18, 45, tzinfo=timezone.utc)
        self.assertEqual(
            plugin._vpp_resume_decision(plugin.VPP_IDLE, self._event(start, end), now),
            "idle")

    def test_decision_idle_when_no_event(self):
        now = datetime(2026, 7, 6, 18, 45, tzinfo=timezone.utc)
        self.assertEqual(
            plugin._vpp_resume_decision(plugin.VPP_ACTIVE, None, now), "idle")


class TestRowStandingCharge(unittest.TestCase):
    """_row_standing_p — the per-day standing charge with its ledger fallback.

    87 of the first 121 live history rows carry no elec_standing_p_day, so the
    fallback is the common path, not the edge case.
    """

    def test_prefers_the_value_frozen_on_the_day(self):
        self.assertEqual(
            plugin.Plugin._row_standing_p({"elec_standing_p_day": 50.0}, 61.5), 50.0)

    def test_falls_back_to_the_current_ledger(self):
        self.assertEqual(plugin.Plugin._row_standing_p({}, 61.5), 61.5)
        self.assertEqual(
            plugin.Plugin._row_standing_p({"elec_standing_p_day": None}, 61.5), 61.5)

    def test_zero_when_nothing_is_known(self):
        # Never invent a charge — understating beats making one up.
        self.assertEqual(plugin.Plugin._row_standing_p({}, None), 0.0)

    def test_non_numeric_falls_through(self):
        self.assertEqual(
            plugin.Plugin._row_standing_p({"elec_standing_p_day": "n/a"}, 61.5), 61.5)
        self.assertEqual(plugin.Plugin._row_standing_p({}, "n/a"), 0.0)

    def test_a_genuine_zero_standing_charge_is_honoured(self):
        self.assertEqual(
            plugin.Plugin._row_standing_p({"elec_standing_p_day": 0.0}, 61.5), 0.0)


class TestPeriodTotalsIdentity(unittest.TestCase):
    """The Period totals row must read as an identity the eye can check:

        solar benefit  =  grid-only  -  elec bill  +  export earned

    It did not before: "Elec bill" carried the standing charge on settled days
    only, and "Grid-only" never carried it at all, so the row was out by one
    standing charge per unsettled day (~£0.62).
    """

    RATE_P, STAND_P, EXPORT_P = 20.0, 61.5, 12.0

    def _periods(self, rows):
        import json, shutil, os as _os
        tmp = _tmpdirs.mkdtemp()
        try:
            with open(_os.path.join(tmp, "daily_history.json"), "w", encoding="utf-8") as f:
                json.dump(rows, f)
            p = _mk_plugin(tmp, _FakeOcto())
            return p._period_economics_summary(
                export_rate_p=self.EXPORT_P, fallback_import_rate_p=self.RATE_P)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _row(self, days_back, settled):
        from datetime import timedelta
        d = (_london_today() - timedelta(days=days_back)).strftime("%Y-%m-%d")
        r = {"date": d, "month": d[:7], "home_kwh": 20.0, "grid_import_kwh": 5.0,
             "grid_export_kwh": 10.0, "rate_today_p": self.RATE_P,
             "export_rate_p": self.EXPORT_P, "elec_standing_p_day": self.STAND_P}
        if settled:
            r.update({"cost_settled": True,
                      "elec_unit_cost_gbp": 5.0 * self.RATE_P / 100.0,
                      "elec_standing_gbp":  self.STAND_P / 100.0})
        return r

    def _assert_identity(self, w):
        self.assertAlmostEqual(
            w["benefit_total_gbp"],
            round(w["no_solar_total_gbp"]
                  - w["elec_whole_house_total_gbp"]
                  + w["export_total_gbp"], 2),
            delta=0.02)

    def test_identity_holds_for_settled_days(self):
        self._assert_identity(self._periods([self._row(n, True) for n in (1, 2, 3)])["week"])

    def test_identity_holds_for_unsettled_days(self):
        # THE BUG: Octopus settles ~a day in arrears, so a 7-day window nearly
        # always holds an unsettled day. Those contributed unit cost only.
        self._assert_identity(self._periods([self._row(n, False) for n in (1, 2, 3)])["week"])

    def test_identity_holds_for_a_mixed_window(self):
        rows = [self._row(1, False), self._row(2, True), self._row(3, True)]
        self._assert_identity(self._periods(rows)["week"])

    def test_unsettled_day_carries_its_standing_charge(self):
        w = self._periods([self._row(1, False)])["week"]
        # unit 5 kWh x 20p = £1.00, plus 61.5p standing = £1.615
        self.assertAlmostEqual(w["elec_whole_house_total_gbp"], 1.615, delta=0.01)

    def test_grid_only_carries_the_standing_charge(self):
        w = self._periods([self._row(1, False)])["week"]
        # 20 kWh x 20p = £4.00, plus the same 61.5p standing charge
        self.assertAlmostEqual(w["no_solar_total_gbp"], 4.62, delta=0.01)

    def test_benefit_is_unchanged_by_the_standing_charge(self):
        # Standing cancels in (no_sol + st) - (imp + st) + exp, so the headline
        # saving must not move. 20x20p - 5x20p + 10x12p = £4.20.
        w = self._periods([self._row(1, False)])["week"]
        self.assertAlmostEqual(w["benefit_total_gbp"], 4.20, delta=0.01)

    def test_calendar_months_report_the_elec_bill_too(self):
        import json, shutil, os as _os
        tmp = _tmpdirs.mkdtemp()
        try:
            with open(_os.path.join(tmp, "daily_history.json"), "w", encoding="utf-8") as f:
                json.dump([self._row(1, False)], f)
            cal = _mk_plugin(tmp, _FakeOcto())._calendar_months_summary(
                export_rate_p=self.EXPORT_P, fallback_import_rate_p=self.RATE_P)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        live = [m for m in cal["months"] if m["days"]]
        self.assertTrue(live, "expected one month with data")
        self._assert_identity(live[0])


class TestWholeHouseCardRateMissing(unittest.TestCase):
    """_wh_build_card must not paint a green "Covered" badge over a bill it
    could not work out. With no unit rate it used to bill the standing charge
    alone, which export nearly always beat."""

    def _card(self, unit_p, import_kwh=8.0, export_kwh=10.0):
        return plugin.Plugin._wh_build_card(
            import_kwh, export_kwh, unit_p, 12.0, 61.5,
            gas_kwh=0.0, gas_unit_p=0.0, gas_standing_p=0.0,
            provisional=True, gas_estimated=False)

    def test_missing_rate_blanks_the_verdict(self):
        c = self._card(None)
        self.assertTrue(c["rate_missing"])
        self.assertIsNone(c["bill_gbp"])
        self.assertIsNone(c["net_gbp"])
        self.assertIsNone(c["covered"])
        self.assertIsNone(c["electric_gbp"])

    def test_known_rate_still_answers(self):
        c = self._card(20.0)
        self.assertFalse(c["rate_missing"])
        self.assertAlmostEqual(c["bill_gbp"], 8.0 * 0.20 + 0.615, delta=0.01)
        self.assertFalse(c["covered"])          # £1.20 export vs £2.22 bill

    def test_no_import_needs_no_rate(self):
        # Nothing drawn from the grid, so a missing rate costs nothing and the
        # card can still be trusted.
        c = self._card(None, import_kwh=0.0)
        self.assertFalse(c["rate_missing"])
        self.assertIsNotNone(c["bill_gbp"])

    def test_zero_export_rate_is_a_real_rate(self):
        # `if export_rate_p else 12.0` silently swapped a genuine 0p for 12p.
        c = plugin.Plugin._wh_build_card(
            0.0, 10.0, 20.0, 0.0, 61.5, 0.0, 0.0, 0.0,
            provisional=True, gas_estimated=False)
        self.assertEqual(c["export_gbp"], 0.0)

    def test_gas_estimated_needs_a_gas_meter(self):
        tmp_rec = {"grid_import_kwh": 5.0, "grid_export_kwh": 10.0,
                   "rate_today_p": 20.0, "export_rate_p": 12.0,
                   "elec_standing_p_day": 61.5}
        p = plugin.Plugin.__new__(plugin.Plugin)
        with_gas = p._wh_provisional_from_row(tmp_rec, 61.5, 6.0, 29.0, 8.0, 20.0,
                                              has_gas=True)
        without  = p._wh_provisional_from_row(tmp_rec, 61.5, 6.0, 29.0, 8.0, 20.0,
                                              has_gas=False)
        self.assertTrue(with_gas["gas_estimated"])
        self.assertFalse(without["gas_estimated"])


class TestBatteryCapacityPublished(unittest.TestCase):
    """energy.html hardcoded 35.04 kWh, which is wrong for every other install."""

    def test_capacity_constant_is_sane(self):
        self.assertGreater(plugin.BATTERY_CAPACITY_KWH, 0)

    def test_default_export_rate_constant_exists(self):
        self.assertEqual(plugin.DEFAULT_EXPORT_RATE_P, 12.0)


class TestBackupRuntimeHours(unittest.TestCase):
    """v5.53.0: how long the battery would carry the house, for the power-cut alerts.

    Usable energy is everything ABOVE the discharge cutoff, because the inverter
    stops there — counting the last percent would overstate the backup in the one
    message where being optimistic is worst.
    """

    def test_typical_case(self):
        # 74% of 35.04 kWh above a 1% floor = 25.6 kWh, against a 647 W house.
        hours = plugin._backup_runtime_hours(74.0, 1.0, 35.04, 647.0)
        self.assertAlmostEqual(hours, 25.579 / 0.647, places=1)

    def test_floor_is_subtracted(self):
        with_floor = plugin._backup_runtime_hours(50.0, 10.0, 10.0, 1000.0)
        no_floor   = plugin._backup_runtime_hours(50.0, 0.0, 10.0, 1000.0)
        self.assertEqual(with_floor, 4.0)     # (50-10)% of 10 kWh at 1 kW
        self.assertEqual(no_floor, 5.0)
        self.assertLess(with_floor, no_floor)

    def test_at_or_below_floor_is_zero_not_negative(self):
        self.assertEqual(plugin._backup_runtime_hours(1.0, 1.0, 35.04, 500.0), 0.0)
        self.assertEqual(plugin._backup_runtime_hours(0.5, 1.0, 35.04, 500.0), 0.0)

    def test_unknown_inputs_return_none(self):
        # None rather than a number — the caller omits the line instead of guessing.
        self.assertIsNone(plugin._backup_runtime_hours(None, 1.0, 35.04, 647.0))
        self.assertIsNone(plugin._backup_runtime_hours(74.0, 1.0, 35.04, None))
        self.assertIsNone(plugin._backup_runtime_hours("abc", 1.0, 35.04, 647.0))

    def test_zero_or_negative_load_returns_none(self):
        # A meter dropping out mid-outage must not divide by zero or read as forever.
        self.assertIsNone(plugin._backup_runtime_hours(74.0, 1.0, 35.04, 0.0))
        self.assertIsNone(plugin._backup_runtime_hours(74.0, 1.0, 35.04, -50.0))

    def test_zero_capacity_returns_none(self):
        self.assertIsNone(plugin._backup_runtime_hours(74.0, 1.0, 0.0, 647.0))


class TestFormatRuntime(unittest.TestCase):
    """v5.53.0: the runtime figure has to read well on a phone at 3am."""

    def test_minutes_under_the_hour(self):
        self.assertEqual(plugin._format_runtime(0.5), "30 minutes")

    def test_one_decimal_to_half_a_day(self):
        self.assertEqual(plugin._format_runtime(3.25), "3.2 hours")

    def test_whole_hours_to_two_days(self):
        self.assertEqual(plugin._format_runtime(21.4), "21 hours")

    def test_days_beyond_two(self):
        self.assertEqual(plugin._format_runtime(60.0), "2.5 days")

    def test_capped_at_ten_days(self):
        self.assertEqual(plugin._format_runtime(500.0), "10+ days")

    def test_none_and_zero_return_none(self):
        self.assertIsNone(plugin._format_runtime(None))
        self.assertIsNone(plugin._format_runtime(0.0))
        self.assertIsNone(plugin._format_runtime("abc"))


class TestLockoutMessage(unittest.TestCase):
    """v5.53.0: the restore alert must name BOTH ways the export lockout ends.

    26-Jul-2026: an 83-second cut was followed by export correctly resuming at 74%
    on the solar-refill rule, from a plugin whose message had promised 85%. The
    behaviour was right and the sentence was wrong, which is indistinguishable
    from a fault when you are reading it on a phone.
    """

    def test_names_both_release_rules(self):
        msg = plugin._lockout_message(True, "12:41", 85.0)
        self.assertIn("12:41", msg)
        self.assertIn("85%", msg)
        self.assertIn("solar", msg.lower())

    def test_floor_is_not_hardcoded(self):
        msg = plugin._lockout_message(True, "12:41", 70.0)
        self.assertIn("70%", msg)
        self.assertNotIn("85%", msg)

    def test_export_disabled_says_so(self):
        msg = plugin._lockout_message(False, "12:41", 85.0)
        self.assertIn("switched off", msg)
        self.assertNotIn("12:41", msg)      # no lockout time when nothing is held

    def test_no_end_time_omits_the_paragraph(self):
        self.assertIsNone(plugin._lockout_message(True, "", 85.0))

    # --- v5.54.0: say WHICH way the solar rule has gone, with the figures ---

    def test_outlook_yes_says_export_restarts(self):
        msg = plugin._lockout_message(True, "12:40", 85.0, {
            "releases": True, "surplus_kwh": 10.6, "needed_kwh": 4.6, "is_daytime": True})
        self.assertIn("should refill the battery to 85% on its own", msg)
        self.assertIn("10.6 kWh spare", msg)
        self.assertIn("4.6 kWh needed", msg)
        self.assertIn("selling spare solar may restart sooner", msg)
        self.assertNotIn("within the minute", msg)      # the next check may say no

    def test_every_answer_ends_with_what_it_means_for_the_flux_sale(self):
        seen = set()
        for outlook in (None, {"releases": True, "is_daytime": True},
                        {"releases": False, "is_daytime": True},
                        {"releases": False, "is_daytime": False},
                        {"releases": False, "is_daytime": True, "surplus_kwh": 9.0, "needed_kwh": 9.0},
                        {"releases": False, "is_daytime": False, "surplus_kwh": 0.0, "needed_kwh": 0.0}):
            without = plugin._lockout_message(True, "3:33pm", 85.0, outlook, min_soc_pct=50.0)
            self.assertTrue(without.endswith("."), without)
            self.assertEqual(plugin._lockout_message(True, "3:33pm", 85.0, outlook, "The sale.", 50.0),
                             without + " The sale.")
            seen.add(without)
        self.assertEqual(len(seen), 6)      # all six answers
        self.assertNotIn("The sale", plugin._lockout_message(False, "3:33pm", 85.0, flux_sale="The sale."))

    def test_what_a_cut_does_to_the_evening_sale_depends_on_when_the_grid_came_back(self):
        """5.154.3: the Flux controller stands aside for all four hours, at any level. A cut
        after 3pm leaves no sale to wait for, so 'waits until 9:02pm' would be wrong."""
        fine, none = ("This evening's Flux sale is not affected.",
                      "There will be no more Flux selling today, because its hours end at 7pm.")
        late = "This evening's Flux sale cannot start before {}, however full the battery is.".format
        for day in ((2026, 12, 22), (2026, 7, 26), (2026, 10, 25), (2027, 3, 28)):
            for (h, m), said in (((0, 0), fine), ((11, 33), fine), ((11, 55), fine), ((11, 56), late("4:01pm")),
                                 ((13, 12), late("5:17pm")), ((14, 54), late("6:59pm")), ((14, 55), none),
                                 ((16, 30), none), ((18, 59), none), ((19, 0), ""), ((23, 30), "")):
                now = datetime(*day, h, m, tzinfo=plugin._london_tz())
                end = plugin._to_london(now.astimezone(timezone.utc) + timedelta(hours=4))
                self.assertEqual(plugin._flux_sale_after_cut(end, now), said, (day, h, m))
                stormy = plugin._flux_sale_after_cut(end, now, storm=True)
                self.assertEqual(stormy, said if said in (none, "") else
                                 "This evening's Flux sale has to wait for the storm warning to end as well.")

    def test_the_sale_is_timed_from_when_the_supervisor_can_really_take_over(self):
        """It waits FLUX_PREEMPT_COOLDOWN_S more after another owner, so a hold that ends at
        6:57pm leaves no sale, and one that ends at 3:58pm makes it a little late."""
        now = datetime(2026, 12, 22, 12, 0, tzinfo=plugin._london_tz())
        said = lambda h, m: plugin._flux_sale_after_cut(now.replace(hour=h, minute=m), now)  # noqa: E731
        with patch.object(plugin, "FLUX_PREEMPT_COOLDOWN_S", 600):
            self.assertIn("before 4:08pm,", said(15, 58))
            self.assertIn("no more Flux selling today", said(18, 50))
        self.assertIn("before 4:03pm,", said(15, 58))
        self.assertIn("before 6:55pm,", said(18, 50))

    def test_in_a_storm_neither_the_clock_nor_the_sun_is_said_to_end_it(self):
        """5.154.3: _apply_storm_override holds export back whatever the sun promises."""
        for outlook in (None, {"releases": True, "surplus_kwh": 9.0, "needed_kwh": 4.0, "is_daytime": True},
                        {"releases": False, "surplus_kwh": 0.0, "needed_kwh": 0.0, "is_daytime": False}):
            for storm, level in ((85.0, 85), (92.0, 92), (60.0, 85)):
                self.assertEqual(
                    plugin._lockout_message(True, "1:33pm", 85.0, outlook, "The sale.", 50.0, storm),
                    f"Until 1:33pm, and for as long as the storm warning lasts, spare solar is sold "
                    f"only while the battery is at {level}% or more. The sale.")
        self.assertIn("switched off", plugin._lockout_message(False, "1:33pm", 85.0, storm_release_pct=85.0))

    def test_outlook_no_in_daylight_says_not_yet_with_figures(self):
        msg = plugin._lockout_message(True, "12:40", 85.0, {
            "releases": False, "surplus_kwh": 3.1, "needed_kwh": 5.9, "is_daytime": True})
        self.assertIn("is not enough to refill the battery to 85% yet", msg)
        self.assertIn("3.1 kWh spare", msg)
        self.assertIn("5.9 kWh needed", msg)
        self.assertIn("forecast improves", msg)

    def test_outlook_no_at_night_does_not_dangle_a_forecast(self):
        # At night there is no forecast to improve — saying so would be false hope.
        msg = plugin._lockout_message(True, "01:40", 85.0, {
            "releases": False, "surplus_kwh": 0.0, "needed_kwh": 6.0, "is_daytime": False})
        self.assertIn("no solar left today", msg)
        self.assertNotIn("forecast improves", msg)
        self.assertIn("85%", msg)

    def test_outlook_none_falls_back_to_naming_both_rules(self):
        # Unknown must not be dressed up as either answer.
        msg = plugin._lockout_message(True, "12:40", 85.0, None)
        self.assertIn("or if today's solar can refill", msg)
        self.assertNotIn("not enough", msg)
        self.assertNotIn("should refill", msg)

    def test_missing_figures_still_gives_the_verdict(self):
        msg = plugin._lockout_message(True, "12:40", 85.0,
                                      {"releases": True, "is_daytime": True})
        self.assertIn("should refill the battery to 85% on its own", msg)
        self.assertNotIn("kWh spare", msg)      # no invented numbers

    def test_a_nearly_full_battery_is_not_told_to_wait_until_it_is_nearly_full(self):
        for day in (True, False):
            msg = plugin._lockout_message(True, "9:02pm", 85.0, {
                "releases": day, "surplus_kwh": 0.0, "needed_kwh": 0.0, "is_daytime": day}, min_soc_pct=50.0)
            self.assertEqual(msg, "With the battery at 85% or more, spare solar can still be sold. If it "
                                  "drops below that, export is held off until 9:02pm as a precaution.")

    def test_a_low_battery_on_a_sunny_day_is_given_the_real_reason(self):
        level = {"releases": False, "surplus_kwh": 19.7, "needed_kwh": 19.7, "is_daytime": True}
        self.assertNotIn("not enough", plugin._lockout_message(True, "12:40pm", 85.0, level, min_soc_pct=50.0))
        out = {"releases": False, "surplus_kwh": 35.0, "needed_kwh": 19.7, "is_daytime": True}
        msg = plugin._lockout_message(True, "12:40pm", 85.0, out, min_soc_pct=50.0)
        self.assertIn("should refill the battery to 85% on its own (35.0 kWh spare against the 19.7 kWh "
                      "needed), but the plugin does not go by that until the battery reaches 50%.", msg)
        self.assertNotIn("not enough", msg)


class TestPowerCutStatusLines(unittest.TestCase):
    """v5.53.0: assembly of the alert body. A missing reading costs one line,
    never the message."""

    class _Stub:
        def __init__(self, prefs, data, outlook=None):
            self.pluginPrefs = prefs
            self.latest_inverter_data = data
            self._outlook = outlook
            self.store = {}

        def _flux_enabled(self):
            return plugin.Plugin._flux_enabled(self)

        def _storm_export_release_pct(self):
            return plugin.Plugin._storm_export_release_pct(self)

        def _storm_release_now_pct(self):
            return plugin.Plugin._storm_release_now_pct(self)

        def _power_cut_lockout_min_soc(self):
            return plugin.Plugin._power_cut_lockout_min_soc(self)

        def _power_cut_lockout_soc_floor(self):
            return plugin.Plugin._power_cut_lockout_soc_floor(self)

        def _power_cut_lockout_end(self):
            return plugin.Plugin._power_cut_lockout_end(self)

        def _power_cut_lockout_end_local(self):
            return plugin.Plugin._power_cut_lockout_end_local(self)

        def _solar_refill_outlook(self, soc_pct):
            # Stubbed: the outlook needs the whole manager + forecast stack.
            # Its own arithmetic is covered by TestSolarRefillOutlook.
            return self._outlook

    def _lines(self, kind, prefs=None, data=None, outlook=None, storm="none"):
        prefs = dict(prefs or {})
        prefs.setdefault("batteryCapacityKwh", "35.04")
        prefs.setdefault("batteryHealthCutoff", "1")
        stub = self._Stub(prefs, data if data is not None else {}, outlook)
        stub.store["storm_level"] = storm
        return plugin.Plugin._power_cut_status_lines(stub, kind)

    def test_lost_reports_battery_load_and_runtime(self):
        lines = self._lines("lost", data={"batterySoc": 74.0, "homePowerWatts": 647.0})
        self.assertEqual(len(lines), 1)
        self.assertIn("74%", lines[0])
        self.assertIn("647 W", lines[0])
        self.assertIn("carry it for about", lines[0])

    def test_restore_adds_the_lockout_paragraph(self):
        restored = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        lines = self._lines(
            "restored",
            prefs={"exportEnabled": True, "powerRestoredTime": restored},
            data={"batterySoc": 74.0, "homePowerWatts": 647.0},
        )
        self.assertEqual(len(lines), 2)
        self.assertIn("backup", lines[0])
        self.assertIn("Export is held off until", lines[1])

    def test_missing_soc_drops_only_the_battery_line(self):
        restored = (datetime.now(timezone.utc)).isoformat()
        lines = self._lines(
            "restored",
            prefs={"exportEnabled": True, "powerRestoredTime": restored},
            data={},                       # partial Modbus read — no SOC at all
        )
        self.assertEqual(len(lines), 1)
        self.assertIn("Export is held off", lines[0])

    def test_missing_load_still_reports_the_battery(self):
        lines = self._lines("lost", data={"batterySoc": 74.0})
        self.assertEqual(len(lines), 1)
        self.assertIn("74%", lines[0])
        self.assertNotIn("drawing", lines[0])
        self.assertNotIn("about", lines[0])   # no runtime without a load figure

    def test_lost_never_mentions_the_lockout(self):
        # The lockout only exists after a restore. Quoting a stale powerRestoredTime
        # during a live outage would be nonsense.
        stale = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        lines = self._lines(
            "lost",
            prefs={"exportEnabled": True, "powerRestoredTime": stale},
            data={"batterySoc": 74.0, "homePowerWatts": 647.0},
        )
        self.assertEqual(len(lines), 1)
        self.assertNotIn("Export", lines[0])

    def test_corrupt_restored_time_omits_the_lockout_paragraph(self):
        lines = self._lines(
            "restored",
            prefs={"exportEnabled": True, "powerRestoredTime": "not-a-date"},
            data={"batterySoc": 74.0, "homePowerWatts": 647.0},
        )
        self.assertEqual(len(lines), 1)          # battery line only, no bad time quoted

    def test_the_message_gives_the_minimum_from_the_settings(self):
        line = self._lines("restored", data={"batterySoc": 40.0}, prefs={
            "exportEnabled": True, "powerRestoredTime": "2026-12-22T09:33:00+00:00",
            "powerCutLockoutMinSocPct": "45"}, outlook={
            "releases": False, "surplus_kwh": 35.0, "needed_kwh": 19.7, "is_daytime": True})[-1]
        self.assertIn("until the battery reaches 45%", line)

    def test_lockout_end_is_four_hours_after_the_restore(self):
        restored = datetime(2026, 7, 26, 7, 40, 52, tzinfo=timezone.utc)
        stub = self._Stub({"powerRestoredTime": restored.isoformat()}, {})
        # 07:40 UTC + 4h = 11:40 UTC = 12:40 BST. Asserted exactly: the module
        # resolves Europe/London through stdlib zoneinfo, so there is no longer a
        # pytz-less host to tolerate — and "12:40 or 11:40" would have passed on
        # the silent-UTC bug this release removes.
        self.assertEqual(plugin.Plugin._power_cut_lockout_end_local(stub), "12:40pm")

    def test_the_flux_sale_is_spoken_of_only_on_flux_and_while_one_could_run_today(self):
        flux = {"fluxEnabled": True, "fluxCommissioned": True}
        for storm, told in (("yellow", True), ("red", True), ("none", False), ("clear", False)):
            with patch.object(plugin, "_london_now", return_value=datetime(
                    2026, 12, 22, 9, 33, tzinfo=plugin._london_tz())):
                line = self._lines("restored", data={}, storm=storm, prefs={
                    "exportEnabled": True, "powerRestoredTime": "2026-12-22T09:33:00+00:00", **flux})[-1]
            self.assertEqual("storm warning to end as well" in line, told, line)
            self.assertEqual("for as long as the storm warning lasts" in line, told, line)
        for prefs, hour, said in ((flux, 9, "This evening's Flux sale is not affected."),
                                  (flux, 13, "Flux sale cannot start before 5:38pm, however full the battery is."),
                                  (flux, 18, "no more Flux selling today, because its hours end at 7pm."),
                                  (flux, 19, None), (flux, 23, None),
                                  ({}, 9, None), ({"fluxEnabled": True}, 9, None)):
            for month in (12, 7):               # the restore time is kept in UTC
                now = datetime(2026, month, 22, hour, 33, tzinfo=plugin._london_tz())
                with patch.object(plugin, "_london_now", return_value=now):
                    lines = self._lines("restored", data={}, prefs={"exportEnabled": True,
                        "powerRestoredTime": now.astimezone(timezone.utc).isoformat(), **prefs})
                if said:
                    self.assertTrue(lines[-1].endswith(said), lines[-1])
                else:
                    self.assertNotIn("Flux", lines[-1], (prefs, hour, month))


class TestSolarRefillOutlook(unittest.TestCase):
    """v5.54.0: the alert works out whether today's solar will refill the reserve,
    instead of leaving the reader to guess which of the two rules applies to them.

    Uses the manager's OWN balance so the message and the decision cannot disagree,
    and returns None — not a guess — whenever it cannot be worked out.
    """

    class _Balance:
        def __init__(self, is_daytime=True, battery_kwh=26.1,
                     remaining_solar_kwh=21.3, remaining_home_to_dusk_kwh=10.7):
            self.is_daytime                 = is_daytime
            self.battery_kwh                = battery_kwh
            self.remaining_solar_kwh        = remaining_solar_kwh
            self.remaining_home_to_dusk_kwh = remaining_home_to_dusk_kwh

    class _Manager:
        def __init__(self, balance):
            self._balance = balance

        def _calculate_24h_balance(self, snapshot):
            if self._balance is None:
                raise RuntimeError("no forecast yet")
            return self._balance

    class _Stub:
        def __init__(self, balance, prefs=None):
            self.pluginPrefs = prefs if prefs is not None else {}
            self.manager     = TestSolarRefillOutlook._Manager(balance)

        def _build_manager_snapshot(self, soc, export_enabled, vpp):
            return object()

        def _power_cut_lockout_soc_floor(self):
            return plugin.Plugin._power_cut_lockout_soc_floor(self)

        def _power_cut_lockout_min_soc(self):
            return plugin.Plugin._power_cut_lockout_min_soc(self)

    def _outlook(self, soc, balance, prefs=None):
        prefs = dict(prefs or {})
        prefs.setdefault("batteryCapacityKwh", "35.04")
        return plugin.Plugin._solar_refill_outlook(self._Stub(balance, prefs), soc)

    def test_this_mornings_figures_release(self):
        # 26-Jul-2026 09:00: 21.3 kWh solar left vs 10.7 to dusk = 10.6 spare;
        # 85% of 35.04 = 29.78 kWh floor, battery 26.1 → 3.68 short, × 1.25 = 4.6.
        out = self._outlook(74.5, self._Balance())
        self.assertTrue(out["releases"])
        self.assertAlmostEqual(out["surplus_kwh"], 10.6, places=1)
        self.assertAlmostEqual(out["needed_kwh"], 4.6, places=1)

    def test_needed_quotes_the_margin_inflated_bar(self):
        # The gate is needed × 1.25, so quoting the raw gap would understate it
        # and make a "not yet" verdict look wrong to anyone checking the sums.
        out = self._outlook(74.5, self._Balance())
        raw = 29.784 - 26.1
        self.assertGreater(out["needed_kwh"], raw)
        self.assertAlmostEqual(out["needed_kwh"],
                               raw * plugin.POWER_CUT_LOCKOUT_REFILL_MARGIN, places=2)

    def test_dull_day_holds(self):
        out = self._outlook(74.5, self._Balance(remaining_solar_kwh=12.0,
                                                remaining_home_to_dusk_kwh=10.0))
        self.assertFalse(out["releases"])
        self.assertAlmostEqual(out["surplus_kwh"], 2.0, places=1)

    def test_night_holds_and_reports_night(self):
        out = self._outlook(74.5, self._Balance(is_daytime=False,
                                                remaining_solar_kwh=0.0,
                                                remaining_home_to_dusk_kwh=0.0))
        self.assertFalse(out["releases"])
        self.assertFalse(out["is_daytime"])

    def test_surplus_never_negative(self):
        out = self._outlook(74.5, self._Balance(remaining_solar_kwh=1.0,
                                                remaining_home_to_dusk_kwh=9.0))
        self.assertEqual(out["surplus_kwh"], 0.0)

    def test_unknown_soc_returns_none(self):
        self.assertIsNone(self._outlook(None, self._Balance()))

    def test_balance_failure_returns_none(self):
        # None, not a guess — the caller then names both rules and claims nothing.
        self.assertIsNone(self._outlook(74.5, None))

    def test_below_min_soc_holds_however_good_the_forecast(self):
        out = self._outlook(20.0, self._Balance(battery_kwh=7.0,
                                                remaining_solar_kwh=60.0,
                                                remaining_home_to_dusk_kwh=5.0))
        self.assertFalse(out["releases"])


class TestApplyStormResultLocName(unittest.TestCase):
    """v5.53.0 regression: _apply_storm_result referenced loc_name, which the
    v5.45.0 locking restructure left behind in _check_storm_watch.

    The two bodies that quote it — yellow escalation and the all-clear — raised
    NameError instead of sending. The sting is in the tail: storm_alerted_level
    is only written AFTER a successful send, so a failed all-clear left it stuck
    at the old level and every later storm at or below it was judged "already
    alerted" and stayed silent. Amber and red never quote the name, so those kept
    working, which is why nothing looked broken.

    These tests raise NameError against the pre-fix code.
    """

    class _Stub:
        def __init__(self, store, prefs=None):
            self.store       = store
            self.pluginPrefs = prefs if prefs is not None else {}
            self.sent        = []

        def _send_pushover(self, title, body, priority="0"):
            self.sent.append((title, body, priority))
            return True     # as the real one does when the message went (5.150.22)

        def _save_accumulators(self):
            pass

    def _apply(self, stub, level, reason="test reason"):
        plugin.Plugin._apply_storm_result(stub, level, reason)

    def test_yellow_escalation_sends(self):
        stub = self._Stub({"storm_level": "none", "storm_alerted_level": "none"},
                          {"siteLocationName": "York"})
        self._apply(stub, "yellow")
        self.assertEqual(len(stub.sent), 1)
        self.assertIn("Yellow", stub.sent[0][0])
        self.assertIn("York", stub.sent[0][1])
        self.assertEqual(stub.store["storm_alerted_level"], "yellow")

    def test_all_clear_sends_and_resets_the_latch(self):
        stub = self._Stub({"storm_level": "amber", "storm_alerted_level": "amber"},
                          {"siteLocationName": "York"})
        self._apply(stub, "none")
        self.assertEqual(len(stub.sent), 1)
        self.assertIn("cleared", stub.sent[0][0].lower())
        # The latch MUST reset, or the next storm is judged already-alerted.
        self.assertEqual(stub.store["storm_alerted_level"], "none")

    def test_unset_location_falls_back(self):
        stub = self._Stub({"storm_level": "none", "storm_alerted_level": "none"}, {})
        self._apply(stub, "yellow")
        self.assertIn("your area", stub.sent[0][1])

    def test_amber_and_red_still_send(self):
        for level, word in (("amber", "Amber"), ("red", "RED")):
            stub = self._Stub({"storm_level": "none", "storm_alerted_level": "none"})
            self._apply(stub, level)
            self.assertEqual(len(stub.sent), 1, level)
            self.assertIn(word, stub.sent[0][0])
            self.assertEqual(stub.sent[0][2], "1")      # high priority

    def test_no_alert_when_level_unchanged(self):
        stub = self._Stub({"storm_level": "amber", "storm_alerted_level": "amber"})
        self._apply(stub, "amber")
        self.assertEqual(stub.sent, [])


class TestCheckSavingSessions(unittest.TestCase):
    """Phase 1 (03-Sep-2026) — notify-only, no dispatch change. One Pushover per
    newly-announced future event, deduped and persisted so a restart can't re-send."""

    class _Stub:
        def __init__(self, octopus_data, store=None, prefs=None):
            self.octopus     = MagicMock()
            self.octopus.get_saving_sessions.return_value = octopus_data
            self.store        = store if store is not None else {"saving_sessions_notified": []}
            self.sent         = []
            self.saved        = 0
            self.pluginPrefs  = prefs if prefs is not None else {}
            self.logger       = MagicMock()

        def _send_pushover(self, title, body, priority="0"):
            self.sent.append((title, body, priority))
            return True     # as the real one does when the message went (5.150.22)

        def _save_accumulators(self):
            self.saved += 1

        # The REAL auto-join, not a stub. Every existing test below therefore runs
        # it with the checkbox absent, which is what proves the default-off path is
        # genuinely inert rather than merely untested.
        _auto_join_saving_sessions = plugin.Plugin._auto_join_saving_sessions
        _saving_session_for_us = plugin.Plugin._saving_session_for_us
        # Real too: the alert reads the Happy Hour token cost to say where this
        # session leaves you, and a stubbed constant would test the stub.
        _happy_hour_tokens_required = plugin.Plugin._happy_hour_tokens_required
        # Real too, and this one decides whether the account is committed at all —
        # a stub here would mean every auto-join test ran without the guard.
        _happy_hour_token_verdict = plugin.Plugin._happy_hour_token_verdict
        # v5.112.0: the one owner of "worth joining", which asks the Flux peak
        # first. Real, with Flux unarmed in these prefs, so the token verdict
        # still decides every case below exactly as it did.
        _session_join_verdict     = plugin.Plugin._session_join_verdict
        _session_inside_flux_peak = plugin.Plugin._session_inside_flux_peak
        _flux_armed               = plugin.Plugin._flux_armed
        _flux_enabled             = plugin.Plugin._flux_enabled
        # Real and inert: both return at once with their checkboxes absent.
        _auto_book_happy_hours    = plugin.Plugin._auto_book_happy_hours
        _happy_hour_morning_note  = plugin.Plugin._happy_hour_morning_note
        _happy_hour_slots_by_day  = plugin.Plugin._happy_hour_slots_by_day
        _apply_local_happy_hour_bookings = plugin.Plugin._apply_local_happy_hour_bookings
        # v5.116.0: the history trim is real; claim recording is captured, not run,
        # because it writes a file the stub has no folder for.
        _recent_session_history = plugin.Plugin._recent_session_history

        def _record_free_hour_claims(self, events):
            self.free_hour_events = list(events)
        # staticmethod() is required: aliasing a @staticmethod as a bare class
        # attribute rebinds it as an INSTANCE method, so the stub arrives as the
        # first positional argument. It fails as a TypeError on a date compare,
        # which says nothing at all about the cause.
        happy_hour_slots_left     = staticmethod(plugin.Plugin.happy_hour_slots_left)

    def _check(self, stub):
        plugin.Plugin._check_saving_sessions(stub)

    def _event(self, event_id, start_at, end_at=None, points=800, direction="TURN_DOWN"):
        return {"id": event_id, "code": f"E{event_id}", "start_at": start_at,
                "end_at": end_at, "reward_per_kwh_points": points,
                "direction": direction}

    def _future(self, hours=24):
        return datetime.now(timezone.utc) + timedelta(hours=hours)

    def _past(self, hours=24):
        return datetime.now(timezone.utc) - timedelta(hours=hours)

    def test_new_future_event_sends_one_pushover(self):
        stub = self._Stub({"has_joined": True,
                            "events": [self._event("1", self._future())]})
        self._check(stub)
        self.assertEqual(len(stub.sent), 1)
        self.assertIn("Saving Session", stub.sent[0][0])

    def test_notified_event_id_persisted(self):
        stub = self._Stub({"has_joined": True,
                            "events": [self._event("1", self._future())]})
        self._check(stub)
        self.assertIn("1", stub.store["saving_sessions_notified"])
        self.assertEqual(stub.saved, 1)   # persisted immediately, not on the 5-min cadence

    def test_already_notified_event_not_resent(self):
        stub = self._Stub(
            {"has_joined": True, "events": [self._event("1", self._future())]},
            store={"saving_sessions_notified": ["1"]},
        )
        self._check(stub)
        self.assertEqual(stub.sent, [])
        self.assertEqual(stub.saved, 0)

    def test_past_event_never_notified(self):
        # Guards both a genuinely-past event and one that started before the
        # plugin began watching — neither should ever produce a push.
        stub = self._Stub({"has_joined": True,
                            "events": [self._event("1", self._past())]})
        self._check(stub)
        self.assertEqual(stub.sent, [])

    def test_not_joined_campaign_stays_silent(self):
        stub = self._Stub({"has_joined": False,
                            "events": [self._event("1", self._future())]})
        self._check(stub)
        self.assertEqual(stub.sent, [])

    def test_none_from_api_is_silent_not_fatal(self):
        stub = self._Stub(None)
        self._check(stub)   # must not raise
        self.assertEqual(stub.sent, [])

    def test_api_exception_is_caught_not_fatal(self):
        stub = self._Stub({"has_joined": True, "events": []})
        stub.octopus.get_saving_sessions.side_effect = RuntimeError("boom")
        self._check(stub)   # must not raise
        self.assertEqual(stub.sent, [])

    def test_two_new_events_both_sent_one_save(self):
        stub = self._Stub({"has_joined": True, "events": [
            self._event("1", self._future(24)),
            self._event("2", self._future(48)),
        ]})
        self._check(stub)
        self.assertEqual(len(stub.sent), 2)
        self.assertEqual(stub.saved, 1)   # one persist covers both, not one each

    def test_happy_hour_expiry_note_counts_down_and_then_stops(self):
        """v5.106.1. Octopus: use them by 1 November or they disappear.

        Dated on purpose — a promotion deadline that keeps announcing itself after
        the promotion has ended is worse than silent, and this one WILL rot.
        """
        from datetime import date as _d
        f = plugin.Plugin._happy_hour_expiry_note
        # Extended to 14 February 2027 on 28-10-2026 (the 1 November date is history).
        self.assertIn("14 February", f(today=_d(2027, 1, 25)))
        self.assertIn("20 days left", f(today=_d(2027, 1, 25)))
        self.assertIn("1 day left", f(today=_d(2027, 2, 13)))    # singular
        self.assertEqual(f(today=_d(2027, 2, 14)), "")           # the day it ends
        self.assertEqual(f(today=_d(2027, 3, 1)), "")
        # Far out, the deadline is named but not counted down to.
        far = f(today=_d(2026, 6, 1))
        self.assertIn("14 February", far)
        self.assertNotIn("days left", far)

    def test_the_alert_does_not_contradict_a_budget_refusal(self):
        """v5.107.0. If the plugin declined to join, do not tell him to go and join.

        The alert loop and the join loop are separate, so without this the same
        Pushover would announce a session the plugin had just decided was worthless
        AND instruct him to opt in to it by hand.
        """
        ev = self._event("1", self._future(), points=120)
        ev["direction"] = "TURN_DOWN"
        stub = self._Stub({"has_joined": True, "token_balance": 4, "events": [ev]},
                          prefs={"savingSessionAutoJoin": True,
                                 "happyHourUsableHours": "2"})
        stub.octopus.join_saving_session_event.return_value = {
            "ok": False, "already": False, "permanent": False, "reason": "unused"}
        self._check(stub)
        body = stub.sent[0][1]
        self.assertIn("has not joined it, because", body)
        self.assertNotIn("Join it in the Octopus app", body)

    def test_a_hand_joined_session_is_never_second_guessed(self):
        """With auto-join OFF the decision is his, so the plugin keeps its opinion."""
        ev = self._event("1", self._future(), points=120)
        ev["direction"] = "TURN_DOWN"
        stub = self._Stub({"has_joined": True, "token_balance": 4, "events": [ev]},
                          prefs={"happyHourUsableHours": "2"})
        self._check(stub)
        body = stub.sent[0][1]
        self.assertNotIn("has not joined it, because", body)
        self.assertIn("Join it in the Octopus app", body)

    def test_message_leads_with_the_free_hour_not_the_money(self):
        """v5.106.1. CliveS, 15-Sep-2026, on why he runs these at all:

        "The reason i export at an Octopus Saving Session is it gives me a 1 hour
        free token, 2 needed, for an hour of free electricity on a Saturday or
        Sunday, the export amount I earn is not the reason for the export, it is
        secondary."

        Octopus agree — two successful Power Downs unlock one Weekend Happy Hour.
        v5.106.0 led on the pence and closed by comparing the session unfavourably
        with an Axle event: true about the cash, and it reads as "not worth
        bothering with" about the thing that is actually the point.
        """
        stub = self._Stub({"has_joined": True,
                            "events": [self._event("1", self._future(), points=120)]})
        self._check(stub)
        body = stub.sent[0][1]
        self.assertIn("free hour", body)
        self.assertNotIn("Axle", body)
        # The free hour must be named before the money, not tacked on after it.
        self.assertLess(body.index("free hour"), body.index("Octopoints are change"))

    def test_message_prices_the_bonus_in_pence_not_octopoints(self):
        """Still true, just no longer the headline. One point is an eighth of a penny."""
        stub = self._Stub({"has_joined": True,
                            "events": [self._event("1", self._future(), points=120)]})
        self._check(stub)
        body = stub.sent[0][1]
        self.assertIn("15p a unit", body)         # 120 / 8
        self.assertIn("added to what the export itself earns", body)
        self.assertNotIn("120", body)             # never the raw points figure

    def test_token_progress_is_reported_only_when_octopus_supplied_it(self):
        """A guessed tally about a free hour is worse than none at all.

        The balance comes from the API payload — `_check_saving_sessions` writes the
        store key from `token_balance` on every fetch — so a test that seeds only the
        store proves nothing about the live path.
        """
        ev = [self._event("1", self._future(), points=120)]
        quiet = self._Stub({"has_joined": True, "events": ev},
                           store={"saving_sessions_notified": []})
        self._check(quiet)
        self.assertNotIn("token", quiet.sent[0][1])

        known = self._Stub({"has_joined": True, "events": ev, "token_balance": 1},
                           store={"saving_sessions_notified": []})
        self._check(known)
        self.assertIn("one token", known.sent[0][1])
        self.assertIn("unlock a free hour", known.sent[0][1])   # 1 + this one >= 2

    def test_token_progress_says_step_when_the_pair_is_not_yet_complete(self):
        known = self._Stub({"has_joined": True, "token_balance": 0,
                            "events": [self._event("1", self._future(), points=120)]},
                           store={"saving_sessions_notified": []})
        self._check(known)
        body = known.sent[0][1]
        self.assertIn("Octopus report no tokens and an hour costs two", body)
        self.assertIn("step towards the next", body)
        self.assertNotIn("0 tokens", body)


class TestSavingSessionPushoverWording(unittest.TestCase):
    """v5.109.4. CliveS, 17-Sep-2026: fix the wording. Plain English, ASCII, people's
    times, and never an instruction he cannot act on."""

    def _run(self, store=None, prefs=None, hours=6, join_result=None, capacity=None):
        from zoneinfo import ZoneInfo
        T = TestCheckSavingSessions
        now = datetime.now(timezone.utc)
        start = (now + timedelta(days=1)).astimezone(ZoneInfo("Europe/London")).replace(
            hour=18, minute=0, second=0, microsecond=0)
        ev = T._event(T, "7", start.astimezone(timezone.utc),
                      start.astimezone(timezone.utc) + timedelta(hours=1), points=68)
        ev["capacity"] = capacity
        stub = T._Stub({"has_joined": True, "token_balance": 1, "events": [ev]},
                       store=store, prefs=prefs)
        stub._saving_session_for_us = lambda e: True
        # These tests cover wording for an eligible session. Eligibility has its
        # own date-bound tests; the live scheme expiry must not change this case.
        stub._session_join_verdict = lambda *args: (True, "")
        if join_result is not None:
            stub.octopus.join_saving_session_event.return_value = join_result
        plugin.Plugin._check_saving_sessions(stub)
        return stub

    def test_times_and_day_read_as_a_person_says_them(self):
        stub = self._run()
        title, body, _ = stub.sent[0]
        self.assertIn("tomorrow from 6pm to 7pm", body)
        self.assertNotIn("18:00", body)
        self.assertTrue(title.startswith("Saving Session tomorrow"))

    def test_body_is_ascii_sentences_without_dumps(self):
        for prefs in ({}, {"savingSessionAutoJoin": True}):
            with self.subTest(prefs=prefs):
                stub = self._run(prefs=prefs, join_result={
                    "ok": False, "already": False, "permanent": False, "reason": "net"})
                title, body, _ = stub.sent[0]
                for text in (title, body):
                    text.encode("ascii")
                    self.assertNotIn("|", text)
                    self.assertNotIn("=", text)
                    self.assertNotIn("NOT OPTED IN", text)
                self.assertTrue(body.endswith("."))

    def test_a_session_this_account_cannot_join_is_not_pushed(self):
        for kw, marked in (({"store": {"saving_sessions_notified": [],
                                       "saving_sessions_join_refused": ["E7"]}}, True),
                           # Review 06-12-2026, finding 79: a full session is not
                           # pushed, but it is not marked as announced either, so
                           # it is told if places come free and it is joined.
                           ({"capacity": "FULL"}, False)):
            with self.subTest(kw=kw):
                stub = self._run(**kw)
                self.assertEqual(stub.sent, [])
                self.assertEqual("7" in stub.store["saving_sessions_notified"], marked)

    def test_auto_join_that_failed_briefly_does_not_send_him_to_the_app(self):
        stub = self._run(prefs={"savingSessionAutoJoin": True}, join_result={
            "ok": False, "already": False, "permanent": False, "reason": "net"})
        title, body, _ = stub.sent[0]
        self.assertIn("try again within the hour", body)
        self.assertNotIn("Octopus app", body)

    def test_joined_says_so_in_the_title(self):
        stub = self._run(prefs={"savingSessionAutoJoin": True, "savingSessionExport": True})
        title, body, _ = stub.sent[0]
        self.assertTrue(title.endswith("you are in"))
        self.assertIn("the battery will export for it", body)

    def test_clock_words(self):
        from datetime import datetime as dt
        self.assertEqual(plugin._clock_words(dt(2026, 9, 17, 18, 0)), "6pm")
        self.assertEqual(plugin._clock_words(dt(2026, 9, 17, 16, 30)), "4:30pm")
        self.assertEqual(plugin._clock_words(dt(2026, 9, 17, 12, 0)), "midday")
        self.assertEqual(plugin._clock_words(dt(2026, 9, 17, 0, 0)), "midnight")
        self.assertEqual(plugin._clock_words(dt(2026, 9, 17, 9, 0)), "9am")


class TestSavingSessionsDedupeIdTypes(unittest.TestCase):
    """Dedupe must not depend on the id's Python type.

    GraphQL's ID type is SPECIFIED to serialise as a string; this payload happens
    to return an int. A raw comparison against a persisted set therefore works
    right up until Octopus changes that, at which point every hourly poll
    re-announces the same session. Found 03-Sep-2026 by seeding the store with a
    string id in a probe and watching a supposedly-deduped event notify again.
    """

    def _run(self, stored, event_id):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"saving_sessions_notified": stored}
        p.pluginPrefs = {}
        sent = []
        p._send_pushover = lambda t, b, priority="0": sent.append(t)
        p._save_accumulators = lambda: None
        start = datetime.now(timezone.utc) + timedelta(hours=3)
        p.octopus = types.SimpleNamespace(get_saving_sessions=lambda: {
            "has_joined": True,
            "events": [{"id": event_id, "code": "E1", "start_at": start,
                        "end_at": start + timedelta(hours=1),
                        "reward_per_kwh_points": 61, "joined": True}],
        })
        with patch.object(plugin, "log", lambda *a, **k: None):
            p._check_saving_sessions()
        return sent

    def test_int_id_against_str_store_is_deduped(self):
        self.assertEqual(self._run(["5899"], 5899), [])

    def test_str_id_against_int_store_is_deduped(self):
        # The migration direction: a set persisted by an earlier version as ints.
        self.assertEqual(self._run([5899], "5899"), [])

    def test_a_genuinely_new_event_still_notifies(self):
        # The negative control — the guard must not swallow everything.
        self.assertEqual(len(self._run(["1234"], 5899)), 1)


class TestHappyHourWindowReader(unittest.TestCase):
    """The two readers share ONE cache, so the risk is cross-contamination:
    a turn-down must never be driven as a happy hour, or vice versa."""

    def _p(self, rows, hh=True, ss=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"saving_sessions_windows": rows}
        p.pluginPrefs = {"happyHourImport": hh, "savingSessionExport": ss}
        return p

    def _row(self, direction, start_h=-0.25, end_h=0.75):
        now = datetime.now(timezone.utc)
        return {"id": 1, "points": 0, "direction": direction,
                "start": (now + timedelta(hours=start_h)).isoformat(),
                "end":   (now + timedelta(hours=end_h)).isoformat()}

    def test_a_live_happy_hour_is_returned(self):
        w = self._p([self._row("WEEKEND_HAPPY_HOUR")])._happy_hour_window()
        self.assertIsNotNone(w)
        self.assertAlmostEqual(w["hours"], 1.0, places=2)

    def test_a_turn_down_is_NOT_returned_as_a_happy_hour(self):
        self.assertIsNone(self._p([self._row("TURN_DOWN")])._happy_hour_window())

    def test_a_happy_hour_is_NOT_returned_as_a_turn_down(self):
        self.assertIsNone(self._p([self._row("WEEKEND_HAPPY_HOUR")])._saving_session_window())

    def test_each_reader_picks_its_own_from_a_mixed_cache(self):
        rows = [self._row("TURN_DOWN"), self._row("WEEKEND_HAPPY_HOUR")]
        p = self._p(rows)
        self.assertEqual(p._happy_hour_window()["direction"], "WEEKEND_HAPPY_HOUR")
        self.assertEqual(p._saving_session_window()["direction"], "TURN_DOWN")

    def test_each_pref_gates_only_its_own_feature(self):
        rows = [self._row("TURN_DOWN"), self._row("WEEKEND_HAPPY_HOUR")]
        p = self._p(rows, hh=False, ss=True)
        self.assertIsNone(p._happy_hour_window())
        self.assertIsNotNone(p._saving_session_window())
        p = self._p(rows, hh=True, ss=False)
        self.assertIsNotNone(p._happy_hour_window())
        self.assertIsNone(p._saving_session_window())

    def test_string_false_pref_is_off(self):
        p = self._p([self._row("WEEKEND_HAPPY_HOUR")])
        p.pluginPrefs = {"happyHourImport": "false"}
        self.assertIsNone(p._happy_hour_window())

    def test_a_future_or_past_window_is_not_live(self):
        self.assertIsNone(self._p([self._row("WEEKEND_HAPPY_HOUR", 2, 3)])._happy_hour_window())
        self.assertIsNone(self._p([self._row("WEEKEND_HAPPY_HOUR", -3, -2)])._happy_hour_window())

    def test_a_row_with_no_direction_is_never_driven(self):
        row = self._row("WEEKEND_HAPPY_HOUR"); del row["direction"]
        self.assertIsNone(self._p([row])._happy_hour_window())


class TestSavingSessionDirectionGuard(unittest.TestCase):
    """Only a TURN_DOWN is earned by exporting.

    A TURN_UP session wants MORE consumption and a WEEKEND_HAPPY_HOUR is free
    power you want to USE — exporting the battery into either is backwards, and
    both arrive in the SAME feed: 12 of the 62 events on this account are happy
    hours. Introspected the live schema 03-Sep-2026:
    SavingSessionsFlowDirection = TURN_DOWN | TURN_UP | WEEKEND_HAPPY_HOUR.
    Same class as the Axle import/export guard (v5.57.0), which shipped without
    one and would have self-driven a 4 kW export through an IMPORT event.
    """

    def _windows(self, direction, joined=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"saving_sessions_notified": []}
        p.pluginPrefs = {"savingSessionExport": True}
        p._send_pushover = lambda *a, **k: None
        p._save_accumulators = lambda: None
        start = datetime.now(timezone.utc) + timedelta(hours=2)
        p.octopus = types.SimpleNamespace(get_saving_sessions=lambda: {
            "has_joined": True,
            "events": [{"id": 1, "code": "E", "start_at": start,
                        "end_at": start + timedelta(hours=1),
                        "reward_per_kwh_points": 61, "joined": joined,
                        "direction": direction}],
        })
        with patch.object(plugin, "log", lambda *a, **k: None):
            p._check_saving_sessions()
        return p.store.get("saving_sessions_windows")

    def test_turn_down_is_cached(self):
        self.assertEqual(len(self._windows("TURN_DOWN")), 1)

    def test_turn_up_is_never_cached(self):
        # Power Up wants MORE consumption — exporting would be exactly backwards.
        self.assertEqual(self._windows("TURN_UP"), [])

    def test_weekend_happy_hour_never_drives_an_export(self):
        # v5.82.0 asserted a happy hour was never CACHED. v5.83.0 caches it on
        # purpose so the import feature can find it, and the protection moved to
        # per-reader filtering. The INTENT is unchanged and is what's asserted
        # here: a happy hour must never reach the export path. Exporting through
        # free electricity wastes it and drains the battery.
        rows = self._windows("WEEKEND_HAPPY_HOUR")
        self.assertEqual([r["direction"] for r in rows], ["WEEKEND_HAPPY_HOUR"])
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"saving_sessions_windows": rows}
        p.pluginPrefs = {"savingSessionExport": True}
        # Cached, but invisible to the export reader — even mid-window.
        import datetime as _dt
        mid = _dt.datetime.fromisoformat(rows[0]["start"]) + _dt.timedelta(minutes=5)
        self.assertIsNone(p._saving_session_window(now_utc=mid))

    def test_unknown_direction_is_never_cached(self):
        # A direction Octopus adds later must not be assumed safe to export into.
        self.assertEqual(self._windows("SOME_NEW_THING"), [])
        self.assertEqual(self._windows(""), [])

    def test_a_turn_down_not_opted_into_is_still_not_cached(self):
        # Both gates must hold, not either.
        self.assertEqual(self._windows("TURN_DOWN", joined=False), [])


class TestSavingSessionsCadence(unittest.TestCase):
    """Hourly normally, 10-minutely once a session is imminent.

    Opting in is a tap the owner makes in the Octopus app, often shortly before
    the window, and the `joined` flag gates the export — so on a flat hourly
    cadence an opt-in at 17:45 would not be seen until after an 18:00 session
    had started.
    """

    def _p(self, next_start):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"saving_sessions_next_start": next_start}
        return p

    def _iso(self, hours):
        return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()

    def test_hourly_when_nothing_is_scheduled(self):
        self.assertEqual(self._p("")._saving_sessions_interval(),
                         plugin.SAVING_SESSIONS_INTERVAL)

    def test_hourly_when_the_next_session_is_days_away(self):
        self.assertEqual(self._p(self._iso(30))._saving_sessions_interval(),
                         plugin.SAVING_SESSIONS_INTERVAL)

    def test_ten_minutely_when_a_session_is_imminent(self):
        self.assertEqual(self._p(self._iso(1.5))._saving_sessions_interval(),
                         plugin.SAVING_SESSIONS_SOON_INTERVAL)

    def test_back_to_hourly_once_the_start_has_passed(self):
        # A start in the past must not pin it at the fast cadence for ever.
        self.assertEqual(self._p(self._iso(-3))._saving_sessions_interval(),
                         plugin.SAVING_SESSIONS_INTERVAL)

    def test_a_malformed_stamp_never_raises(self):
        self.assertEqual(self._p("not-a-date")._saving_sessions_interval(),
                         plugin.SAVING_SESSIONS_INTERVAL)


class TestSavingSessionWindow(unittest.TestCase):
    """The manager-cycle read: pure, cache-only, and gated on the pref."""

    def _p(self, windows, enabled=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"saving_sessions_windows": windows}
        p.pluginPrefs = {"savingSessionExport": enabled}
        return p

    def _win(self, start_h, end_h, direction="TURN_DOWN"):
        # `direction` became required in v5.83.0 when the happy-hour reader began
        # sharing this cache. A row without one is NEVER driven (see
        # test_a_row_with_no_direction_is_never_driven below) — these fixtures
        # carry it because that is what _check_saving_sessions now writes.
        now = datetime.now(timezone.utc)
        row = {"id": "1", "points": 61,
               "start": (now + timedelta(hours=start_h)).isoformat(),
               "end":   (now + timedelta(hours=end_h)).isoformat()}
        if direction is not None:
            row["direction"] = direction
        return row

    def test_live_window_is_returned_with_its_length(self):
        w = self._p([self._win(-0.25, 0.75)])._saving_session_window()
        self.assertIsNotNone(w)
        self.assertAlmostEqual(w["hours"], 1.0, places=2)

    def test_future_window_is_not_live(self):
        self.assertIsNone(self._p([self._win(2, 3)])._saving_session_window())

    def test_past_window_is_not_live(self):
        self.assertIsNone(self._p([self._win(-3, -2)])._saving_session_window())

    def test_pref_off_means_never(self):
        self.assertIsNone(self._p([self._win(-0.25, 0.75)], enabled=False)
                          ._saving_session_window())

    def test_pref_string_false_is_off(self):
        # Indigo re-serialises a saved checkbox as the STRING "false", and bare
        # bool("false") is True — the trap this pref reads through as_bool to dodge.
        p = self._p([self._win(-0.25, 0.75)])
        p.pluginPrefs = {"savingSessionExport": "false"}
        self.assertIsNone(p._saving_session_window())

    def test_a_row_with_no_direction_is_never_driven(self):
        # Fail closed, symmetric with the happy-hour reader: an untagged row is
        # not evidence of a turn-down, and driving the battery off one would be
        # guessing.
        self.assertIsNone(self._p([self._win(-0.25, 0.75, direction=None)])
                          ._saving_session_window())

    def test_a_malformed_row_is_skipped_not_guessed(self):
        p = self._p([{"id": "x", "start": "nonsense", "end": "nonsense"},
                     self._win(-0.25, 0.75)])
        self.assertIsNotNone(p._saving_session_window())


class TestVppEventStr(unittest.TestCase):
    """v5.55.1 — the dashboard's VPP window used to be a hardcoded "".

    `/api/status` published `"event_str": ""` as a literal from the day the
    block was written, so every consumer that appends it rendered "VPP event
    announced:" and then stopped. The one fact worth showing — WHEN — was the
    one that was missing, and it went unseen because nothing had ever taken
    that branch: the feed was dead (see 5.55.0) so no event had reached it.

    The empty string still has to mean "say nothing", because the callers all
    guard on falsiness — so the tests below pin BOTH directions: a real window
    renders, and a missing or malformed one renders nothing rather than a
    half-sentence or an exception.
    """

    def _p(self, event):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"vpp_event": event}
        return p

    def _utc(self, y, m, d, hh, mm):
        return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)

    def test_todays_window_is_short(self):
        # 18:00Z = 19:00 BST — and the local conversion is the point: printing
        # the stored UTC raw would read an hour early all summer.
        # London's date, as _vpp_event_str reads it: the host's own date is
        # another day for part of every day on a machine set to another zone.
        today = plugin._london_now().date()
        ev = {"start_time": datetime(today.year, today.month, today.day, 18, 0, tzinfo=timezone.utc),
              "end_time":   datetime(today.year, today.month, today.day, 19, 0, tzinfo=timezone.utc)}
        s = self._p(ev)._vpp_event_str()
        self.assertRegex(s, r"^\d{2}:\d{2}-\d{2}:\d{2}$")
        self.assertNotIn("/", s)          # today's window carries no date

    def test_other_day_window_carries_the_date(self):
        ev = {"start_time": self._utc(2026, 3, 20, 18, 0),
              "end_time":   self._utc(2026, 3, 20, 19, 30)}
        s = self._p(ev)._vpp_event_str()
        self.assertIn("20/03", s)
        self.assertIn("-", s)

    def test_no_event_says_nothing(self):
        self.assertEqual(self._p(None)._vpp_event_str(), "")
        self.assertEqual(self._p({})._vpp_event_str(), "")

    def test_half_an_event_says_nothing(self):
        # A start with no end must not render "19:00-" .
        ev = {"start_time": self._utc(2026, 3, 20, 18, 0), "end_time": None}
        self.assertEqual(self._p(ev)._vpp_event_str(), "")

    def test_malformed_event_does_not_raise(self):
        # This runs inside the /api/status build — an exception here would blank
        # the whole payload and take every dashboard card with it.
        ev = {"start_time": "not-a-datetime", "end_time": "nor-this"}
        self.assertEqual(self._p(ev)._vpp_event_str(), "")


class TestVppShortfallAlert(unittest.TestCase):
    """Pre-charge Pushovers a heads-up when the battery is short (v5.58.0).

    Before this, a shortfall produced ONE log line and nothing else, so the
    first anyone knew of an under-delivered window was the settlement figure
    days later. Axle opt SigEnergy members in BY DEFAULT from 08-Aug-2026, and
    their new short-notice events give as little as 2 h — far less room for
    solar to top the battery up before the window opens."""

    def _p(self, soc_pct, cap_kwh=35.04, max_export_kw=4.0, daytime=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.modbus = MagicMock()
        p.store  = {}
        p.pluginPrefs = {
            "batteryCapacityKwh": str(cap_kwh),
            "maxExportKw":        str(max_export_kw),
            "dawnSocTarget":      "15",
        }
        p.latest_inverter_data      = {"batterySoc": soc_pct}
        p._event_is_daytime         = MagicMock(return_value=daytime)
        p._set_vpp_discharge_cutoff = MagicMock()
        p._vpp_transition           = MagicMock()
        p._vpp_event_str            = MagicMock(return_value="21:00-22:00")
        p._send_pushover            = MagicMock()
        return p

    @staticmethod
    def _event(hours=1.0):
        start = datetime.now(timezone.utc) + timedelta(minutes=30)
        return {
            "start_time":   start,
            "end_time":     start + timedelta(hours=hours),
            "duration_hrs": hours,
        }

    def test_sufficient_soc_sends_nothing(self):
        """A full battery must stay silent — an alert per event would be noise
        that trains the reader to ignore the one that matters."""
        p = self._p(soc_pct=95.0)
        p._start_vpp_precharge(self._event())
        p._send_pushover.assert_not_called()

    def test_shortfall_alerts(self):
        p = self._p(soc_pct=5.0)
        p._start_vpp_precharge(self._event())
        p._send_pushover.assert_called_once()

    def test_alert_is_priority_zero_so_quiet_hours_can_suppress_it(self):
        """Nothing can be done about it at 03:00 — pre-charge never imports by
        design — so this must never override quiet hours."""
        p = self._p(soc_pct=5.0)
        p._start_vpp_precharge(self._event())
        self.assertEqual(p._send_pushover.call_args.kwargs.get("priority"), "0")

    def test_body_carries_the_figures_and_the_window(self):
        p = self._p(soc_pct=5.0)
        p._start_vpp_precharge(self._event())
        body = p._send_pushover.call_args.args[1]
        # Review 06-12-2026, finding 47: the window is said in words built from
        # the event itself ("from 9pm to 10pm tonight"), not "21:00-22:00".
        self.assertRegex(body, r"The Axle window from \d{1,2}(:\d\d)?[ap]m to ")
        self.assertIn("5%", body)
        self.assertIn("short by", body)
        # It must say the window is still driven, or the reader assumes it isn't.
        self.assertIn("still goes ahead", body)

    def test_night_and_day_name_different_floors(self):
        """The floor decides where export stops, so the message must not
        describe a dawn reserve on a daytime window or the reverse."""
        day = self._p(soc_pct=5.0, daytime=True)
        day._start_vpp_precharge(self._event())
        self.assertIn("health floor", day._send_pushover.call_args.args[1])

        night = self._p(soc_pct=5.0, daytime=False)
        night._start_vpp_precharge(self._event())
        self.assertIn("dawn reserve", night._send_pushover.call_args.args[1])

    def test_a_failing_alert_never_stops_the_window_being_driven(self):
        """This is an advisory on the pre-charge path. A Pushover outage, or a
        bad pref inside the message build, must not cost us the export."""
        p = self._p(soc_pct=5.0)
        p._send_pushover.side_effect = RuntimeError("pushover down")
        p._start_vpp_precharge(self._event())
        p._vpp_transition.assert_called_once_with(plugin.VPP_PRE_CHARGING, preempted=True)

    def test_short_or_not_nothing_is_written_at_t_minus_30(self):
        """5.131.0: the floor is written when the window takes over (T-2min), short
        or not; the shortfall check here is read-only."""
        p = self._p(soc_pct=5.0)
        p._start_vpp_precharge(self._event())
        p._set_vpp_discharge_cutoff.assert_not_called()
        self.assertTrue(p.store["vpp_floor_deferred"])


class TestCostKwhVariables(unittest.TestCase):
    """v5.61.0 — the nine kWh variables are published from the SAME card as
    the costs beside them.

    They had no writer anywhere in the estate since the Octopus consumption
    script was retired (12-Apr-2026), so they sat frozen next to live money:
    export_today_kwh read 0.000 while export_today_revenue_gbp read GBP 2.12,
    i.e. 17.69 kWh at 12p. The pair is now sourced from one dict, so it cannot
    disagree again.
    """

    # ---- the cards carry the kWh they were costed from ----

    def test_build_card_returns_its_kwh(self):
        card = plugin.Plugin._wh_build_card(
            import_kwh=4.5, export_kwh=17.69, elec_unit_p=26.271,
            export_rate_p=12.0, elec_standing_p=61.518, gas_kwh=7.5,
            gas_unit_p=6.584, gas_standing_p=29.062,
            provisional=True, gas_estimated=False)
        self.assertEqual(card["import_kwh"], 4.5)
        self.assertEqual(card["export_kwh"], 17.69)
        self.assertEqual(card["gas_kwh"], 7.5)

    def test_build_card_kwh_and_money_agree(self):
        """The complaint, stated as an assertion: kWh x rate == the revenue."""
        card = plugin.Plugin._wh_build_card(
            import_kwh=0.0, export_kwh=17.69, elec_unit_p=26.271,
            export_rate_p=12.0, elec_standing_p=0.0, gas_kwh=0.0,
            gas_unit_p=0.0, gas_standing_p=0.0,
            provisional=True, gas_estimated=False)
        self.assertAlmostEqual(
            card["export_kwh"] * 12.0 / 100.0, card["export_gbp"], places=2)

    def test_settled_card_uses_the_kwh_that_was_priced(self):
        """import_kwh_octo is what the settle step billed — NOT grid_import_kwh,
        which is the Sigen CT figure and differs."""
        rec = {
            "cost_settled": True,
            "elec_unit_cost_gbp": 1.18, "elec_standing_gbp": 0.62,
            "gas_unit_cost_gbp": 0.45, "gas_standing_gbp": 0.29,
            "whole_house_bill_gbp": 2.54, "export_revenue_gbp": 2.12,
            "wh_net_gbp": -0.42, "covered": False,
            "import_kwh_octo": 4.49, "grid_import_kwh": 4.61,
            "grid_export_kwh": 17.69, "gas_kwh": 6.777,
        }
        card = plugin.Plugin._wh_card_from_row(rec)
        self.assertEqual(card["import_kwh"], 4.49)
        self.assertNotEqual(card["import_kwh"], 4.61)
        self.assertEqual(card["export_kwh"], 17.69)
        self.assertEqual(card["gas_kwh"], 6.777)

    def test_unsettled_row_returns_no_card(self):
        self.assertIsNone(plugin.Plugin._wh_card_from_row({"cost_settled": False}))

    # ---- the writer publishes them ----

    def _run_writer(self, econ):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.octopus = None
        p.logger = MagicMock()
        p.store = {}
        p._cost_vars_economics = lambda: econ
        p._ensure_var = lambda name, folder_id: 1
        written = {}
        real_variable = getattr(plugin.indigo, "variable", None)
        plugin.indigo.variable = MagicMock()
        plugin.indigo.variable.updateValue.side_effect = (
            lambda vid, value: None)

        # Capture by wrapping _ensure_var instead: the name is what matters.
        names = []

        def _ensure(name, folder_id):
            names.append(name)
            return len(names)
        p._ensure_var = _ensure
        try:
            p._write_cost_variables(folder_id=1)
        finally:
            if real_variable is None:
                delattr(plugin.indigo, "variable")
            else:
                plugin.indigo.variable = real_variable
        # Rebuild name->value from the update calls in order.
        for i, name in enumerate(names):
            written[name] = None
        return names, written

    def test_writer_publishes_all_nine_kwh_variables(self):
        econ = {
            "whole_house": {
                "today":     {"import_kwh": 0.65, "export_kwh": 17.69,
                              "gas_kwh": 23.38, "electric_gbp": 0.79,
                              "gas_gbp": 1.83, "export_gbp": 2.12,
                              "bill_gbp": 2.62},
                "yesterday": {"import_kwh": 0.75, "export_kwh": 16.38,
                              "gas_kwh": 46.40},
            },
            "periods": {"month": {"days": 11, "import_kwh": 16.49,
                                  "export_kwh": 192.14, "gas_kwh": 420.88,
                                  "export_total_gbp": 23.06,
                                  "elec_whole_house_total_gbp": 12.10}},
        }
        names, _ = self._run_writer(econ)
        for expected in ("elec_today_kwh", "gas_today_kwh", "export_today_kwh",
                         "elec_yesterday_kwh", "gas_yesterday_kwh",
                         "export_yesterday_kwh", "elec_month_kwh",
                         "gas_month_kwh", "export_month_kwh"):
            self.assertIn(expected, names, f"{expected} was not published")

    def test_writer_skips_unknown_kwh_rather_than_writing_zero(self):
        """A missing figure must leave the variable ALONE. Writing 0.000 would
        state a measurement we do not have — the failure direction that makes a
        dead sensor look healthy."""
        econ = {
            "whole_house": {"today": {"export_gbp": 2.12}, "yesterday": None},
            "periods": {"month": {"days": 11}},
        }
        names, _ = self._run_writer(econ)
        self.assertNotIn("export_today_kwh", names)
        self.assertNotIn("export_yesterday_kwh", names)
        self.assertNotIn("export_month_kwh", names)

    def test_writer_survives_missing_whole_house_block(self):
        names, _ = self._run_writer({"whole_house": None, "periods": {}})
        self.assertNotIn("export_today_kwh", names)


class TestPeriodKwhTotals(unittest.TestCase):
    """The window's kWh must cover exactly the days its money covers."""

    def _summary(self, records):
        """_period_economics_summary reads daily_history.json out of
        self.data_dir, so the fixture is a real file in a temp dir — stubbing a
        loader that does not exist would have silently tested nothing."""
        import json
        import tempfile
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.store = {}
        p._row_standing_p = lambda rec, fallback: 61.518
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "daily_history.json"), "w",
                      encoding="utf-8") as f:
                json.dump(records, f)
            p.data_dir = d
            return p._period_economics_summary(
                export_rate_p=12.0, fallback_import_rate_p=None)

    def test_rate_less_day_contributes_neither_money_nor_kwh(self):
        today = datetime.now().date()
        day = today.isoformat()
        recs = [
            {"date": day, "home_kwh": 10.0, "grid_import_kwh": 2.0,
             "grid_export_kwh": 5.0, "gas_kwh": 3.0, "rate_today_p": 26.271},
            # No rate at all: its import cost is unknown, so its import kWh are
            # left out. Its export is known and counted.
            {"date": day, "home_kwh": 99.0, "grid_import_kwh": 99.0,
             "grid_export_kwh": 99.0, "gas_kwh": 99.0},
        ]
        out = self._summary(recs)
        month = out.get("month") or {}
        self.assertIn("import_kwh", month)
        self.assertEqual(month["days"], 1)
        self.assertAlmostEqual(month["import_kwh"], 2.0, places=3)
        self.assertAlmostEqual(month["export_kwh"], 104.0, places=3)
        self.assertAlmostEqual(month["gas_kwh"], 3.0, places=3)
        self.assertTrue(month["incomplete"])


class TestVppEndsOnStoredWindow(unittest.TestCase):
    """v5.61.1 — the ACTIVE branch must judge the END against OUR STORED window,
    never the event the Axle API just returned.

    Axle publish the NEXT event within a minute of one finishing. Reading that
    event's end_time made the stop test `now >= <tomorrow> + 2min`, false for a
    further ~21 hours, so the plugin kept self-driving a 4 kW export from the
    battery with a 1% discharge floor and nothing to halt it. Live-hit
    11-Aug-2026: tonight's 19:30-20:30 window was still exporting at 21:15.
    """

    @staticmethod
    def _apply_at(p, event, now):
        """Drive _apply_vpp_event with the clock frozen at `now`.

        It takes no `now` argument — it calls datetime.now(timezone.utc) itself —
        so a subclass is patched in rather than a MagicMock, which would break the
        constructor and every other datetime use inside the call."""
        class _Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return now
        real = plugin.datetime
        plugin.datetime = _Frozen
        try:
            p._apply_vpp_event(event)
        finally:
            plugin.datetime = real

    def _plugin(self, stored_event, now=None):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.modbus = MagicMock()
        p.latest_inverter_data = {"batterySoc": 80.0}
        p.pluginPrefs = {}
        p.store = {
            "vpp_state": plugin.VPP_ACTIVE,
            "vpp_event": stored_event,
            "vpp_active": True,
            "export_active": True,
            "grid_export_daily_kwh": 40.0,
            "vpp_export_start_kwh": 30.0,
        }
        p._log_vpp_snapshot = MagicMock()
        p._update_vpp_device = MagicMock()
        p._end_vpp_export = MagicMock()
        p._trigger_event = MagicMock()
        p._write_vpp_event_header = MagicMock()
        p._vpp_transition = MagicMock()
        p._restore_discharge_cutoff = MagicMock()
        p._set_vpp_discharge_cutoff = MagicMock()
        p._event_is_daytime = MagicMock(return_value=True)
        return p

    @staticmethod
    def _event(start, end):
        return {"start_time": start, "end_time": end,
                "import_export": "export", "duration_hrs": 1.0}

    def test_future_event_returned_does_not_extend_the_active_window(self):
        now      = datetime(2026, 8, 11, 19, 40, tzinfo=timezone.utc)   # 20:40 BST
        tonight  = self._event(datetime(2026, 8, 11, 18, 30, tzinfo=timezone.utc),
                               datetime(2026, 8, 11, 19, 30, tzinfo=timezone.utc))
        tomorrow = self._event(datetime(2026, 8, 12, 17, 0, tzinfo=timezone.utc),
                               datetime(2026, 8, 12, 18, 0, tzinfo=timezone.utc))
        p = self._plugin(tonight, now)
        self._apply_at(p, tomorrow, now)
        p._end_vpp_export.assert_called_once()
        # And the snapshot must land in TONIGHT's file, not the next event's.
        self.assertIs(p._log_vpp_snapshot.call_args[0][0], tonight)

    def test_window_still_running_is_not_ended_early(self):
        now     = datetime(2026, 8, 11, 19, 0, tzinfo=timezone.utc)     # mid-window
        tonight = self._event(datetime(2026, 8, 11, 18, 30, tzinfo=timezone.utc),
                              datetime(2026, 8, 11, 19, 30, tzinfo=timezone.utc))
        p = self._plugin(tonight, now)
        self._apply_at(p, tonight, now)
        p._end_vpp_export.assert_not_called()

    def test_two_minute_tail_is_still_honoured(self):
        tonight = self._event(datetime(2026, 8, 11, 18, 30, tzinfo=timezone.utc),
                              datetime(2026, 8, 11, 19, 30, tzinfo=timezone.utc))
        # 19:31 — inside the tail, must keep going.
        p = self._plugin(tonight, None)
        self._apply_at(p, tonight, datetime(2026, 8, 11, 19, 31, tzinfo=timezone.utc))
        p._end_vpp_export.assert_not_called()
        # 19:33 — past the tail, must stop.
        p = self._plugin(tonight, None)
        self._apply_at(p, tonight, datetime(2026, 8, 11, 19, 33, tzinfo=timezone.utc))
        p._end_vpp_export.assert_called_once()

    def test_no_stored_window_falls_back_to_the_returned_event(self):
        """Defensive: an ACTIVE state with nothing stored must not crash, and must
        still be able to stop."""
        now     = datetime(2026, 8, 11, 19, 40, tzinfo=timezone.utc)
        tonight = self._event(datetime(2026, 8, 11, 18, 30, tzinfo=timezone.utc),
                              datetime(2026, 8, 11, 19, 30, tzinfo=timezone.utc))
        p = self._plugin(tonight, now)
        p.store["vpp_event"] = None
        self._apply_at(p, tonight, now)
        p._end_vpp_export.assert_called_once()


class TestVppOverrunBackstop(unittest.TestCase):
    """v5.62.0 — the SECOND, independent guard on an over-running VPP export.

    v5.61.1 fixed the cause that fired on 11-Aug-2026, but the end-of-window still
    depended on ONE path (_poll_vpp -> _apply_vpp_event). The manager re-drives
    ACTION_VPP_EXPORT from the `vpp_active` boolean and never looks at the clock,
    so anything that stops that poll — axleEnabled unticked, token cleared, a
    raise before the ACTIVE branch, the VPP tick task dying — leaves 4 kW pouring
    out of the battery against a 1% floor for ever.
    """

    END = datetime(2026, 8, 11, 19, 30, tzinfo=timezone.utc)

    def _plugin(self, state=None, event=None):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.store = {
            "vpp_state": plugin.VPP_ACTIVE if state is None else state,
            "vpp_event": {"start_time": self.END - timedelta(hours=1),
                          "end_time": self.END} if event is None else event,
        }
        p._end_vpp_export = MagicMock()
        return p

    @staticmethod
    def _run_at(p, now):
        class _Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return now
        real = plugin.datetime
        plugin.datetime = _Frozen
        try:
            p._check_vpp_overrun()
        finally:
            plugin.datetime = real

    def test_ends_a_window_running_long_past_its_end(self):
        p = self._plugin()
        self._run_at(p, self.END + timedelta(minutes=16))
        p._end_vpp_export.assert_called_once()

    def test_tonights_actual_overshoot_would_have_been_caught(self):
        """11-Aug: the export was still running 45 min past the end."""
        p = self._plugin()
        self._run_at(p, self.END + timedelta(minutes=45))
        p._end_vpp_export.assert_called_once()

    def test_never_truncates_a_live_window(self):
        p = self._plugin()
        self._run_at(p, self.END - timedelta(minutes=10))
        p._end_vpp_export.assert_not_called()

    def test_leaves_the_primary_path_room_to_work(self):
        """The poll stops at end+2min; the backstop must not race it."""
        p = self._plugin()
        self._run_at(p, self.END + timedelta(minutes=3))
        p._end_vpp_export.assert_not_called()

    def test_inactive_state_is_untouched(self):
        p = self._plugin(state=plugin.VPP_IDLE)
        self._run_at(p, self.END + timedelta(hours=5))
        p._end_vpp_export.assert_not_called()

    def test_missing_end_time_does_nothing_rather_than_guessing(self):
        p = self._plugin(event={"start_time": self.END})
        self._run_at(p, self.END + timedelta(hours=5))
        p._end_vpp_export.assert_not_called()

    def test_no_stored_event_does_nothing(self):
        p = self._plugin(event={})
        self._run_at(p, self.END + timedelta(hours=5))
        p._end_vpp_export.assert_not_called()

    def test_a_failure_inside_the_backstop_cannot_break_the_evaluate(self):
        p = self._plugin()
        p._end_vpp_export.side_effect = RuntimeError("modbus down")
        self._run_at(p, self.END + timedelta(minutes=30))   # must not raise


class TestPluginClassStructure(unittest.TestCase):
    """A syntax check is NOT a structure check.

    While adding the v5.63.0 filter a module-level helper was inserted INSIDE the
    class body. `py_compile` passed — the file is valid Python — but the unindented
    `def` TERMINATED the class, so every method below it became a nested function
    and `Plugin` silently lost them. Nothing would have failed until the plugin
    tried to call one at runtime. This pins the shape, not just the syntax.
    """

    CORE_METHODS = (
        "startup", "shutdown", "runConcurrentThread",
        "_evaluate_manager_impl", "_poll_vpp", "_apply_vpp_event",
        "_end_vpp_export", "_check_vpp_overrun", "_summarise_vpp_event",
        "_write_cost_variables", "_verify_ems_registers",
    )

    def _plugin_class(self):
        import ast
        import _plugin_source
        tree = _plugin_source.plugin_tree()
        return tree, next(n for n in tree.body
                          if isinstance(n, ast.ClassDef) and n.name == "Plugin")

    def test_core_methods_are_really_on_the_class(self):
        # A core method may live in class Plugin or in one of its plugin_*.py mixins
        # (find_method looks in all of them and fails when there is none); either way
        # it must be reachable on the finished class.
        import _plugin_source
        missing = []
        for m in self.CORE_METHODS:
            try:
                _plugin_source.find_method(m)
            except AssertionError:
                missing.append(m)
        self.assertEqual(missing, [], f"not methods of Plugin or its mixins: {missing}")
        self.assertEqual([m for m in self.CORE_METHODS if not hasattr(plugin.Plugin, m)], [])

    def test_the_class_still_holds_the_bulk_of_the_code(self):
        """A dedent mid-class silently moves everything below it out. If this
        number collapses, that is what happened."""
        import ast
        _tree, cls = self._plugin_class()
        methods = [n for n in cls.body if isinstance(n, ast.FunctionDef)]
        # Exact floor: each split stage lowers it to the new exact count of methods left in Plugin.
        self.assertGreaterEqual(len(methods), 33,
                           f"Plugin has only {len(methods)} methods — class body truncated?")

    def test_module_helpers_are_not_nested_inside_the_class(self):
        import ast
        tree, _cls = self._plugin_class()
        mod = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.assertIn("_snapshot_in_window", mod)


class TestSnapshotWindowFilter(unittest.TestCase):
    """v5.63.0 — one window's readings must never be summarised into another's."""

    EV = {"duration_hrs": 1.0}

    def test_in_window_snapshot_kept(self):
        self.assertTrue(plugin._snapshot_in_window({"event_elapsed_secs": 1800.0}, self.EV))

    def test_lead_in_and_trail_kept(self):
        self.assertTrue(plugin._snapshot_in_window({"event_elapsed_secs": -0.66}, self.EV))
        self.assertTrue(plugin._snapshot_in_window({"event_elapsed_secs": 3720.0}, self.EV))

    def test_the_real_11_aug_pollution_is_rejected(self):
        """31 snapshots landed in the next event's file at elapsed -1288 min."""
        self.assertFalse(plugin._snapshot_in_window({"event_elapsed_secs": -1288.6 * 60}, self.EV))

    def test_two_hour_window_keeps_its_second_hour(self):
        """Tomorrow's event is 2 h — a 1 h assumption would drop half of it."""
        self.assertTrue(plugin._snapshot_in_window({"event_elapsed_secs": 7000.0},
                                                   {"duration_hrs": 2.0}))
        self.assertFalse(plugin._snapshot_in_window({"event_elapsed_secs": 7000.0},
                                                    {"duration_hrs": 1.0}))

    def test_unknown_elapsed_or_duration_is_kept_not_dropped(self):
        self.assertTrue(plugin._snapshot_in_window({}, self.EV))
        self.assertTrue(plugin._snapshot_in_window({"event_elapsed_secs": "x"}, self.EV))
        self.assertTrue(plugin._snapshot_in_window({"event_elapsed_secs": 99999.0}, {}))


class TestVppHandbackConfirmation(unittest.TestCase):
    """v5.64.0 — the hand-back at window end must be CONFIRMED, not assumed.

    Until v5.64 set_self_consumption()'s return value was discarded, so a
    rejected / clamped / socket-dead write left the inverter selling the battery
    while the state machine reported IDLE, and only the ~15-minute manager cycle
    put it right. Predbat hit the same class of bug on the cloud path (#4477).
    """

    def _p(self, connected=True, results=(True,)):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.debug  = False
        p.modbus = MagicMock()
        p.modbus.connected = connected
        p.modbus.set_self_consumption.side_effect = list(results)
        p.store = {
            "vpp_state":              plugin.VPP_ACTIVE,
            "export_active":          True,
            "import_active":          False,
            "grid_export_daily_kwh":  10.0,
            "vpp_export_start_kwh":   6.0,
            "vpp_handback_pending":   False,
        }
        p._restore_discharge_cutoff = MagicMock()
        p._vpp_transition           = MagicMock()
        p._trigger_event            = MagicMock()
        p._vpp_event_log_path       = MagicMock(return_value="/dev/null")
        return p

    # ---- _end_vpp_export -------------------------------------------------

    def test_completion_flag_is_present_when_transition_saves(self):
        p = self._p()
        captured = []
        p._vpp_transition.side_effect = lambda state: captured.append(
            p.store.get("had_vpp_today", False))
        p._end_vpp_export(datetime.now(timezone.utc), {})
        self.assertEqual(captured, [True])

    def test_confirmed_handback_leaves_no_pending_flag(self):
        p = self._p(results=(True,))
        p._end_vpp_export(datetime.now(timezone.utc), {})
        self.assertFalse(p.store["vpp_handback_pending"])
        self.assertEqual(p.modbus.set_self_consumption.call_count, 1)

    def test_failed_write_is_retried_once_immediately(self):
        p = self._p(results=(False, True))
        p._end_vpp_export(datetime.now(timezone.utc), {})
        self.assertEqual(p.modbus.set_self_consumption.call_count, 2)
        self.assertFalse(p.store["vpp_handback_pending"])

    def test_both_attempts_failing_raises_the_flag_and_warns(self):
        p = self._p(results=(False, False))
        p._end_vpp_export(datetime.now(timezone.utc), {})
        self.assertTrue(p.store["vpp_handback_pending"])

    def test_disconnected_modbus_does_not_claim_success(self):
        """The old code called through `if self.modbus:` with no connected check."""
        p = self._p(connected=False)
        p._end_vpp_export(datetime.now(timezone.utc), {})
        p.modbus.set_self_consumption.assert_not_called()
        self.assertTrue(p.store["vpp_handback_pending"])

    def test_state_machine_still_reaches_idle_when_handback_fails(self):
        """It must never wedge in ACTIVE — terminate, then keep re-asserting."""
        p = self._p(results=(False, False))
        p._end_vpp_export(datetime.now(timezone.utc), {})
        p._vpp_transition.assert_called_once_with(plugin.VPP_IDLE)
        self.assertFalse(p.store["export_active"])

    # ---- _retry_vpp_handback --------------------------------------------

    def _r(self, pending=True, state=None, connected=True, ok=True,
           export=False, imp=False):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.modbus = MagicMock()
        p.modbus.connected = connected
        p.modbus.set_self_consumption.return_value = ok
        p.store = {
            "vpp_handback_pending": pending,
            "vpp_state":            state or plugin.VPP_IDLE,
            "export_active":        export,
            "import_active":        imp,
        }
        return p

    def test_retry_is_a_no_op_when_nothing_pending(self):
        p = self._r(pending=False)
        p._retry_vpp_handback()
        p.modbus.set_self_consumption.assert_not_called()

    def test_retry_clears_flag_on_success(self):
        p = self._r()
        p._retry_vpp_handback()
        p.modbus.set_self_consumption.assert_called_once()
        self.assertFalse(p.store["vpp_handback_pending"])

    def test_retry_keeps_trying_while_it_fails(self):
        p = self._r(ok=False)
        p._retry_vpp_handback()
        self.assertTrue(p.store["vpp_handback_pending"])

    def test_retry_never_writes_during_a_live_window(self):
        """Re-asserting 0x02 mid-event would kill a paid export."""
        p = self._r(state=plugin.VPP_ACTIVE)
        p._retry_vpp_handback()
        p.modbus.set_self_consumption.assert_not_called()
        self.assertFalse(p.store["vpp_handback_pending"])

    def test_retry_stands_down_if_an_export_or_import_is_engaged(self):
        for kwargs in ({"export": True}, {"imp": True}):
            p = self._r(**kwargs)
            p._retry_vpp_handback()
            p.modbus.set_self_consumption.assert_not_called()
            self.assertFalse(p.store["vpp_handback_pending"])

    def test_retry_waits_quietly_while_the_socket_is_down(self):
        p = self._r(connected=False)
        p._retry_vpp_handback()
        p.modbus.set_self_consumption.assert_not_called()
        self.assertTrue(p.store["vpp_handback_pending"])   # still owed

    def test_engaging_a_window_cancels_a_pending_retry(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.debug  = False
        p.store  = {"vpp_state": plugin.VPP_IDLE, "vpp_handback_pending": True}
        p._vpp_transition(plugin.VPP_PRE_CHARGING)
        self.assertFalse(p.store["vpp_handback_pending"])

class TestNoTestsStrandedBelowMain(unittest.TestCase):
    """Every test class must sit ABOVE the `if __name__ == "__main__"` block.

    `unittest.main()` calls sys.exit(), so a class defined BELOW that block is
    never reached on a direct `python3 test_x.py` run — it is collected only by
    an importing runner. The two disagreed silently: test_plugin.py ran 223
    tests directly against 263 imported, and test_openmeteo_forecast.py 36
    against 41, so 45 tests — including every VPP guard added in v5.61.1
    through v5.64.0 — were invisible to anyone following the repo's own
    documented "run it directly" instructions. CI used discover() and was fine,
    which is exactly why nobody noticed.

    Structural, not behavioural: it asserts the shape that keeps the other
    tests reachable, so it has to be a test rather than a comment.
    """

    @staticmethod
    def _stranded(paths):
        """Every "file:line Class" defined below a file's __main__ block."""
        import ast
        import os
        offenders = []
        for path in paths:
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            main_line = None
            for node in tree.body:
                if (isinstance(node, ast.If)
                        and isinstance(node.test, ast.Compare)
                        and isinstance(node.test.left, ast.Name)
                        and node.test.left.id == "__name__"):
                    main_line = node.lineno
            if main_line is None:
                continue
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.lineno > main_line:
                    offenders.append(
                        f"{os.path.basename(path)}:{node.lineno} {node.name}")
        return offenders

    def test_no_class_defined_after_the_main_block(self):
        # The tests live HERE, in tests/suite, since 30-11-2026. Until the
        # 06-12-2026 review this looked in the plugin bundle, where there are
        # none, so it scanned nothing and passed whatever this folder held.
        import glob
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        paths = sorted(glob.glob(os.path.join(here, "test_*.py")))
        self.assertGreater(len(paths), 50, "the scan found too few test files "
                           "to be looking in the right folder")
        self.assertIn(os.path.abspath(__file__), [os.path.abspath(p) for p in paths])
        offenders = self._stranded(paths)
        self.assertEqual(
            offenders, [],
            "test class(es) defined below the __main__ block are unreachable on "
            "a direct run — move the __main__ block to the end of the file: "
            + ", ".join(offenders))

    def test_the_scan_can_find_a_stranded_class(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            bad = os.path.join(folder, "test_bad.py")
            with open(bad, "w", encoding="utf-8") as handle:
                handle.write("import unittest\n\n\nclass Above(unittest.TestCase):\n"
                             "    pass\n\n\nif __name__ == '__main__':\n"
                             "    unittest.main()\n\n\nclass Below(unittest.TestCase):\n"
                             "    pass\n")
            good = os.path.join(folder, "test_good.py")
            with open(good, "w", encoding="utf-8") as handle:
                handle.write("import unittest\n\n\nclass Above(unittest.TestCase):\n"
                             "    pass\n\n\nif __name__ == '__main__':\n"
                             "    unittest.main()\n")
            self.assertEqual(self._stranded([bad, good]), ["test_bad.py:12 Below"])


class TestScheduledImportRetraction(unittest.TestCase):
    """v5.65.0 — a queued grid import must not outlive the decision that queued it.

    ACTION_SCHEDULE_IMPORT stored a time that NOTHING cleared but the firing
    itself. When a later evaluate stopped wanting the import the stored time
    survived, fired with no fresh check, and the anti-oscillation guard in the
    SELF_CONSUMPTION branch then HELD the unwanted import until the stored target
    SOC was reached. On Tracker the midnight-deferral path arms this ~8 hours
    ahead — a long time for the forecast to improve. Cost per occurrence: 10 kW
    of grid import nobody wanted, against the whole point of the plugin.

    Two lenses of the review found this independently, one via a changed
    decision and one via pause.
    """

    def _p(self, action, scheduled=True, import_active=False, paused=False):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p.modbus      = MagicMock()
        p.modbus.connected = True
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        # The SELF_CONSUMPTION branch reads the last inverter poll to spot a stuck
        # mode; an empty dict is the honest "nothing polled yet" state.
        p.latest_inverter_data = {}
        p._restore_import_cutoff = MagicMock()
        p._set_import_cutoff     = MagicMock()
        p._trigger_event         = MagicMock()
        p.store = {
            "import_active":         import_active,
            "export_active":         False,
            "manager_paused":        paused,
            "import_scheduled_time": (datetime(2026, 8, 13, 0, 5, tzinfo=timezone.utc)
                                      if scheduled else None),
            "import_scheduled_logged": True,
            "import_target_soc":     12.0,
            "vpp_active":            False,
        }
        dec = MagicMock()
        dec.action = action
        return p, dec

    def test_a_different_decision_retracts_the_schedule(self):
        p, dec = self._p(plugin.ACTION_SELF_CONSUMPTION)

        p._act_on_decision(dec)

        self.assertIsNone(p.store["import_scheduled_time"],
            "a decision other than SCHEDULE_IMPORT means the manager changed its "
            "mind — the queued import must be retracted")

    def test_the_schedule_survives_while_still_wanted(self):
        """SCHEDULE_IMPORT is re-emitted every tick while the import is wanted."""
        p, dec = self._p(plugin.ACTION_SCHEDULE_IMPORT)
        dec.scheduled_time = datetime(2026, 8, 13, 0, 5, tzinfo=timezone.utc)

        p._act_on_decision(dec)

        self.assertIsNotNone(p.store["import_scheduled_time"])

    def test_a_running_import_is_not_retracted_here(self):
        """Stopping an in-flight import is STOP_IMPORT's job, not this guard's."""
        p, dec = self._p(plugin.ACTION_SELF_CONSUMPTION, import_active=True)

        p._act_on_decision(dec)

        self.assertIsNotNone(p.store["import_scheduled_time"],
            "must not clear bookkeeping out from under a running import")


class TestScheduledImportSafety(unittest.TestCase):
    """v5.65.0 — the firing path's own guards."""

    def _p(self, target_soc, paused=False, due=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p.modbus      = MagicMock()
        p.modbus.force_charge.return_value = True
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        when = datetime.now(timezone.utc) - timedelta(minutes=1 if due else -60)
        p.store = {
            "import_scheduled_time": when,
            "import_target_soc":     target_soc,
            "manager_paused":        paused,
            "import_active":         False,
            "had_import_today":      False,
        }
        p._set_import_cutoff = MagicMock()
        p._trigger_event     = MagicMock()
        return p

    def test_zero_target_does_not_become_a_100_percent_cutoff(self):
        """`(target or 100.0)` turned 0.0 into 'charge to full'.

        0.0 is exactly what an intervening completed import leaves behind, so the
        backstop meant to STOP a runaway import became permission for one.
        """
        p = self._p(target_soc=0.0)

        p._check_scheduled_import_impl()

        self.assertTrue(p.modbus.force_charge.called)
        cutoff = p.modbus.force_charge.call_args.kwargs["cutoff_soc"]
        self.assertLess(cutoff, 100.0,
            "a 0.0 target must fall back to the conservative default, not 100%")
        self.assertAlmostEqual(cutoff, 15.0, places=3)

    def test_a_paused_manager_does_not_fire_the_import(self):
        p = self._p(target_soc=12.0, paused=True)

        p._check_scheduled_import_impl()

        self.assertFalse(p.modbus.force_charge.called,
            "the schedule check runs outside the paused gate — it must refuse "
            "to drive the inverter while the manager is paused")
        self.assertIsNotNone(p.store["import_scheduled_time"],
            "held, not cancelled — resuming should keep the queued import")

    def test_power_follows_the_configured_inverter_rating(self):
        p = self._p(target_soc=12.0)
        p.pluginPrefs = {"inverterMaxKw": "15.0"}

        p._check_scheduled_import_impl()

        self.assertEqual(p.modbus.force_charge.call_args.args[0], 15000,
            "hardcoded 10000 W was right only on a 10 kW inverter")


class TestScheduledImportVppGate(unittest.TestCase):
    """v5.71.1 — a queued import must not fire inside a paid export window.

    `_check_scheduled_import_impl` runs from the 10s TICK and gated only on
    `manager_paused`, so it fired on the clock alone. The manager's own VPP
    override (which returns ACTION_VPP_EXPORT and retracts the queue) only
    re-evaluates on the ~15-minute cycle, and that retraction is skipped once an
    import is already running — so a schedule armed for a time inside a window
    started Charge Grid First at up to inverterMaxKw mid-export, buying at the
    import rate through the hour we are paid a premium to sell, with
    _verify_ems_registers deliberately standing down for the duration.

    Low odds on Tracker (no cheap window, so the deferral path rarely arms) but
    routine on a time-of-use tariff, which is where this house is heading.
    """

    def _p(self, vpp_state, due=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p.modbus      = MagicMock()
        p.modbus.force_charge.return_value = True
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        when = datetime.now(timezone.utc) - timedelta(minutes=1 if due else -60)
        p.store = {
            "import_scheduled_time": when,
            "import_target_soc":     12.0,
            "manager_paused":        False,
            "vpp_state":             vpp_state,
            "import_active":         False,
            "had_import_today":      False,
        }
        p._set_import_cutoff = MagicMock()
        p._trigger_event     = MagicMock()
        return p

    def test_an_active_window_holds_the_queued_import(self):
        p = self._p(plugin.VPP_ACTIVE)

        p._check_scheduled_import_impl()

        self.assertFalse(p.modbus.force_charge.called,
            "a grid charge inside a paid export window forfeits the premium")
        self.assertIsNotNone(p.store["import_scheduled_time"],
            "held, not cancelled — the battery still wants that charge")

    def test_pre_charging_holds_it_too(self):
        """The plugin is already grid-charging to its own target in PRE_CHARGING.

        A second charge command with its own cutoff would fight it.
        """
        p = self._p(plugin.VPP_PRE_CHARGING)

        p._check_scheduled_import_impl()

        self.assertFalse(p.modbus.force_charge.called)
        self.assertIsNotNone(p.store["import_scheduled_time"])

    def test_announced_does_NOT_hold_it(self):
        """An announcement can be hours ahead.

        Charging BEFORE a window is the arbitrage this plugin exists to do, so
        blocking it there would be a worse fault than the one being fixed.
        """
        p = self._p(plugin.VPP_ANNOUNCED)

        p._check_scheduled_import_impl()

        self.assertTrue(p.modbus.force_charge.called,
            "an announced window is not a running one")

    def test_idle_still_fires_normally(self):
        """The regression guard — the common case must be untouched."""
        p = self._p(plugin.VPP_IDLE)

        p._check_scheduled_import_impl()

        self.assertTrue(p.modbus.force_charge.called)
        self.assertIsNone(p.store["import_scheduled_time"],
            "a fired schedule clears itself")

    def test_a_held_schedule_fires_once_the_window_closes(self):
        """Held means deferred, not lost — otherwise the gate is an exclusion."""
        p = self._p(plugin.VPP_ACTIVE)
        p._check_scheduled_import_impl()
        self.assertFalse(p.modbus.force_charge.called)

        p.store["vpp_state"] = plugin.VPP_IDLE
        p._check_scheduled_import_impl()

        self.assertTrue(p.modbus.force_charge.called,
            "the queued import must survive the window and fire afterwards")

    def test_the_hold_is_logged_once_per_window_not_once_per_tick(self):
        """The tick is 10s. One line per window, or it drowns the log."""
        p = self._p(plugin.VPP_ACTIVE)
        with patch.object(plugin, "log") as mock_log:
            for _ in range(5):
                p._check_scheduled_import_impl()
            held = [c for c in mock_log.call_args_list
                    if "Scheduled import held" in str(c)]
        self.assertEqual(len(held), 1, f"expected one hold line, got {len(held)}")

    def test_an_absent_vpp_state_is_treated_as_idle(self):
        """A store without the key must not become a permanent block."""
        p = self._p(plugin.VPP_IDLE)
        del p.store["vpp_state"]

        p._check_scheduled_import_impl()

        self.assertTrue(p.modbus.force_charge.called)


class TestForceGridImportVppGate(unittest.TestCase):
    """v5.71.1 — the manual action carries the same fault, plus one of its own.

    It sets export_active False beneath a state machine that is still driving the
    export, so the store would disagree with the inverter. Refused rather than
    silently held: there is a person behind this one and they deserve an answer.
    """

    def _p(self, vpp_state):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p._state_lock = threading.RLock()
        p.modbus      = MagicMock()
        p.modbus.force_charge.return_value = True
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        p.store = {"vpp_state": vpp_state, "import_active": False,
                   "export_active": True}
        p._set_import_cutoff = MagicMock()
        return p

    @staticmethod
    def _action():
        a = MagicMock()
        a.props = {"powerKw": "5.0", "targetSocPct": "80"}
        return a

    def test_refused_during_an_active_window(self):
        p = self._p(plugin.VPP_ACTIVE)

        p.actionForceGridImport(self._action())

        self.assertFalse(p.modbus.force_charge.called)
        self.assertTrue(p.store["export_active"],
            "the refusal must leave the running export's state alone")

    def test_refused_during_pre_charging(self):
        p = self._p(plugin.VPP_PRE_CHARGING)

        p.actionForceGridImport(self._action())

        self.assertFalse(p.modbus.force_charge.called)

    def test_allowed_when_idle(self):
        """Both-sides guard — a refusal that refuses everything is not a fix."""
        p = self._p(plugin.VPP_IDLE)

        p.actionForceGridImport(self._action())

        self.assertTrue(p.modbus.force_charge.called)
        self.assertEqual(p.modbus.force_charge.call_args.args[0], 5000)


class TestVppPvVerdict(unittest.TestCase):
    """v5.64.0 — the PV verdict reads the window's PEAK, not its minimum.

    v5.56.0 fixed the fully-dark window ("n/a") but left the window that SPANS
    DUSK. The first two-hour event (12-Aug-2026, 18:00-20:00 BST) hit it: PV fell
    naturally 1757 W -> 0 as the sun set, the minimum was 0, and a textbook window
    was reported as "curtailed". Curtailment was not just absent but IMPOSSIBLE —
    in mode 0x05 with charge pinned at 0, PV can only be curtailed above
    house + export cap (~4.99 kW), and it peaked at 1.76 kW.
    """

    @staticmethod
    def _verdict(daytime, pv_watts):
        """The shipped rule, in isolation."""
        max_pv_w = int(max(pv_watts)) if pv_watts else 0
        if not daytime:
            return "n/a (dark window)"
        if pv_watts and max_pv_w > 100:
            return "ran"
        return "curtailed"

    def test_tonights_real_series_reads_ran_not_curtailed(self):
        """PV declining to zero at dusk is sunset, not curtailment."""
        series = [1476, 1459, 1200, 900, 600, 300, 120, 0, 0, 0, 0]
        self.assertEqual(self._verdict(True, series), "ran")

    def test_the_15_jun_failure_is_still_caught(self):
        """Mode 0x06 shut the MPPT off for the whole window — zero throughout."""
        self.assertEqual(self._verdict(True, [0] * 46), "curtailed")

    def test_dark_window_is_still_not_an_alarm(self):
        self.assertEqual(self._verdict(False, [0] * 45), "n/a (dark window)")

    def test_full_sun_throughout_reads_ran(self):
        self.assertEqual(self._verdict(True, [6000] * 40), "ran")

    def test_minimum_based_rule_would_have_failed_this(self):
        """Pins WHY the rule changed: the old test called tonight curtailed."""
        series = [1476, 1459, 1200, 900, 600, 300, 120, 0, 0, 0, 0]
        old_verdict = "ran" if (series and int(min(series)) > 100) else "curtailed"
        self.assertEqual(old_verdict, "curtailed")          # the bug
        self.assertEqual(self._verdict(True, series), "ran")  # the fix

    def test_no_snapshots_is_not_reported_as_healthy(self):
        self.assertEqual(self._verdict(True, []), "curtailed")


class TestVppPvVerdictOnRealSummariser(unittest.TestCase):
    """Drive the SHIPPED _summarise_vpp_event, not a replica of its rule.

    TestVppPvVerdict above re-implements the decision, so it can only ever
    confirm the rule I wrote — it could not have caught the rule being wrong
    in the first place.  This drives the real method over a real JSONL file
    shaped like the 12-Aug-2026 event (PV declining to zero at dusk).
    """

    def _run(self, pv_series, daytime=True, forecast=None, event=None):
        import json as _json
        import tempfile
        from unittest.mock import MagicMock as _MM

        verdict = {}

        class _Rec:
            id = 1
            states = {}
            def updateStatesOnServer(_self, states):
                for st in states:
                    verdict[st["key"]] = st["value"]
            def updateStateOnServer(_self, k, v, **kw):
                verdict[k] = v

        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = _MM()
        p.store = {"vpp_is_daytime": daytime}
        p.pluginPrefs = {}
        p._send_pushover = lambda *a, **k: None
        p._find_device = lambda type_id: _Rec()
        # Absent by default, which is the point: with no forecast the verdict
        # must fall back to the older, noisier rule rather than excusing a zero.
        if forecast is not None:
            p.latest_forecast_data = forecast

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "event.jsonl")
            step = (2.0 * 3600.0) / max(len(pv_series) - 1, 1)
            with open(path, "w", encoding="utf-8") as fh:
                for i, w in enumerate(pv_series):
                    fh.write(_json.dumps({
                        # "type" is REQUIRED: the parser filters on it, and a
                        # fixture without it yields ZERO snapshots — which reads
                        # as "curtailed" and would have passed the control test
                        # for entirely the wrong reason.
                        "type": "snapshot",
                        "event_elapsed_secs": i * step,
                        "pv_w": w, "battery_w": -2000.0, "grid_w": -4000.0,
                        "ems_work_mode": "0x05", "driver": "self",
                    }) + "\n")
            p._vpp_event_log_path = lambda ev: path
            saved_log = plugin.log
            plugin.log = lambda *a, **k: None
            try:
                p._summarise_vpp_event(event or {"duration_hrs": 2.0})
            finally:
                plugin.log = saved_log
        return verdict

    def test_dusk_window_declining_to_zero_reads_ran(self):
        """The 12-Aug-2026 shape: 1757 W falling to 0 as the sun set."""
        v = self._run([1757, 1476, 1200, 900, 600, 300, 120, 40, 0, 0, 0])
        self.assertEqual(v.get("lastVppPvStatus"), "ran")
        self.assertEqual(v.get("lastVppMaxPvW"), 1757)
        self.assertEqual(v.get("lastVppMinPvW"), 0)
        self.assertIs(v.get("lastVppPvSurvived"), True)

    def test_pv_flat_at_zero_all_window_still_reads_curtailed(self):
        """The 15-Jun-2026 fault must still be caught — this is the control."""
        v = self._run([0] * 11)
        self.assertEqual(v.get("lastVppPvStatus"), "curtailed")
        self.assertEqual(v.get("lastVppMaxPvW"), 0)
        self.assertIs(v.get("lastVppPvSurvived"), False)

    def test_dark_window_is_not_an_alarm(self):
        v = self._run([0] * 11, daytime=False)
        self.assertEqual(v.get("lastVppPvStatus"), "n/a (dark window)")
        self.assertIs(v.get("lastVppPvSurvived"), True)


    # ---- v5.73.0: what was EXPECTED, not merely what arrived ----------
    #
    # The 16-Aug-2026 window (20:00-21:00 BST, sunset 20:40) read 0 W across
    # all 48 snapshots and was reported "curtailed". The forecast for that hour
    # was 153 W falling to zero — it had predicted the zero — and curtailment
    # needs PV above house + export cap, roughly 5 kW, at five degrees of
    # elevation. The alarm was about the sun going down.
    DUSK_EVENT = {"duration_hrs": 1.0,
                  "start_time": "2026-08-16T19:00:00+00:00",
                  "end_time":   "2026-08-16T20:00:00+00:00"}
    DUSK_FORECAST = {"_hourly_p50_today": {"2026-08-16 19:00:00": 716,
                                           "2026-08-16 20:00:00": 153,
                                           "2026-08-16 21:00:00": 0}}

    def test_a_zero_the_forecast_predicted_is_not_an_alarm(self):
        v = self._run([0] * 11, forecast=self.DUSK_FORECAST, event=self.DUSK_EVENT)
        self.assertEqual(v.get("lastVppPvStatus"), "n/a (no PV expected)")
        self.assertIs(v.get("lastVppPvSurvived"), True)

    def test_a_zero_the_forecast_did_NOT_predict_is_still_condemned(self):
        # The 15-Jun-2026 fault, with a forecast running to kilowatts. This is
        # the case the whole check exists for and it must not be excused.
        busy = {"_hourly_p50_today": {"2026-08-16 19:00:00": 2600,
                                      "2026-08-16 20:00:00": 4100}}
        v = self._run([0] * 11, forecast=busy, event=self.DUSK_EVENT)
        self.assertEqual(v.get("lastVppPvStatus"), "curtailed")
        self.assertIs(v.get("lastVppPvSurvived"), False)

    def test_an_unknown_forecast_excuses_nothing(self):
        # A forecast that does not cover the window is UNKNOWN, and unknown
        # must not quietly become "expected zero".
        elsewhere = {"_hourly_p50_today": {"2026-07-04 12:00:00": 20}}
        v = self._run([0] * 11, forecast=elsewhere, event=self.DUSK_EVENT)
        self.assertEqual(v.get("lastVppPvStatus"), "curtailed")

    def test_real_pv_still_reads_ran_whatever_the_forecast_said(self):
        v = self._run([1757, 1200, 600, 0, 0], forecast=self.DUSK_FORECAST,
                      event=self.DUSK_EVENT)
        self.assertEqual(v.get("lastVppPvStatus"), "ran")


class TestForecastPeakForWindow(unittest.TestCase):
    """The pure half: what the forecast expected over a window's local hours."""

    HOURLY = {"2026-08-16 19:00:00": 716,
              "2026-08-16 20:00:00": 153,
              "2026-08-16 21:00:00": 0}

    def _local(self, h):
        from london_time import london_localise
        return london_localise(datetime(2026, 8, 16, h, 0))

    def test_takes_the_peak_across_every_hour_touched(self):
        self.assertEqual(
            plugin._forecast_peak_w_for_window(self.HOURLY, self._local(19), self._local(21)),
            716.0)

    def test_a_single_hour_window(self):
        self.assertEqual(
            plugin._forecast_peak_w_for_window(self.HOURLY, self._local(20), self._local(20)),
            153.0)

    def test_unknown_hours_return_None_not_zero(self):
        # None and 0.0 mean opposite things here - one is "no data", the other
        # is "the forecast says nothing will be generated".
        self.assertIsNone(
            plugin._forecast_peak_w_for_window(self.HOURLY, self._local(2), self._local(3)))

    def test_a_forecast_of_genuine_zero_is_zero_not_None(self):
        self.assertEqual(
            plugin._forecast_peak_w_for_window(self.HOURLY, self._local(21), self._local(21)),
            0.0)

    def test_empty_or_missing_inputs(self):
        self.assertIsNone(plugin._forecast_peak_w_for_window({}, self._local(20), self._local(20)))
        self.assertIsNone(plugin._forecast_peak_w_for_window(self.HOURLY, None, None))

    def test_junk_slots_and_values_are_skipped_not_fatal(self):
        junk = dict(self.HOURLY); junk["not-a-date"] = 999; junk["2026-08-16 20:00:00"] = "x"
        self.assertEqual(
            plugin._forecast_peak_w_for_window(junk, self._local(19), self._local(21)),
            716.0)


class TestAnalysePackBalance(unittest.TestCase):
    """analyse_pack_balance — recovering a per-pack signal from the three
    aggregates the inverter actually publishes (v5.68.0).

    The live fixture is the real reading taken while building this: average
    34.9, hottest cluster 39.0, coldest 32.4, four packs. The middle two must
    therefore average (34.9*4 - 39.0 - 32.4)/2 = 34.1, putting the hot end
    4.9 degC clear of its siblings and the cold end only 1.7 — one pack
    running hot, which the plant average alone can never show."""

    def test_live_reading_finds_the_hot_pack(self):
        b = plugin.analyse_pack_balance(34.9, 39.0, 32.4, 4)
        self.assertEqual(b["verdict"], "one_hot")
        self.assertAlmostEqual(b["middle_c"], 34.1, places=1)
        self.assertAlmostEqual(b["hot_gap_c"], 4.9, places=1)
        self.assertAlmostEqual(b["cold_gap_c"], 1.7, places=1)
        self.assertAlmostEqual(b["spread_c"], 6.6, places=1)

    def test_a_lone_cold_pack_is_found_the_same_way(self):
        # Mean sits high, so the LOW end is the one out of step: the middle
        # two must average (33.0*4 - 35.0 - 28.0)/2 = 34.5, which is 6.5 degC
        # clear of the cold end and only 0.5 off the hot one.
        # NB the first draft of this case used (34.0, 35.0, 28.0), which is
        # arithmetically IMPOSSIBLE — it needs the middle two to average 36.5,
        # above the reported maximum — and the guard rightly refused it. The
        # fixture was wrong, not the code.
        b = plugin.analyse_pack_balance(33.0, 35.0, 28.0, 4)
        self.assertEqual(b["verdict"], "one_cold")
        self.assertAlmostEqual(b["middle_c"], 34.5, places=1)

    def test_an_evenly_spread_battery_claims_no_outlier(self):
        b = plugin.analyse_pack_balance(30.0, 31.0, 29.0, 4)
        self.assertEqual(b["verdict"], "even")

    def test_a_wide_but_symmetric_spread_is_still_even(self):
        # both ends equally far from the middle: nothing singles either out
        b = plugin.analyse_pack_balance(30.0, 35.0, 25.0, 4)
        self.assertEqual(b["verdict"], "even")

    def test_a_small_gap_is_not_news_however_lopsided(self):
        b = plugin.analyse_pack_balance(30.05, 30.2, 30.0, 4)
        self.assertEqual(b["verdict"], "even")

    def test_impossible_aggregates_return_nothing_rather_than_fiction(self):
        # a mean outside [min, max] is not the mean of these packs, so every
        # conclusion drawn from it would be invented
        self.assertIsNone(plugin.analyse_pack_balance(50.0, 39.0, 32.4, 4))
        self.assertIsNone(plugin.analyse_pack_balance(10.0, 39.0, 32.4, 4))
        self.assertIsNone(plugin.analyse_pack_balance(34.9, 32.0, 39.0, 4))

    def test_missing_or_junk_figures_return_nothing(self):
        self.assertIsNone(plugin.analyse_pack_balance(None, 39.0, 32.4, 4))
        self.assertIsNone(plugin.analyse_pack_balance(34.9, None, 32.4, 4))
        self.assertIsNone(plugin.analyse_pack_balance(34.9, 39.0, None, 4))
        self.assertIsNone(plugin.analyse_pack_balance("warm", 39.0, 32.4, 4))

    def test_too_few_packs_to_have_an_outlier(self):
        # with two packs the max and min ARE the packs — no middle to be
        # unlike, and an unknown count (0) must not guess
        self.assertIsNone(plugin.analyse_pack_balance(34.9, 39.0, 32.4, 2))
        self.assertIsNone(plugin.analyse_pack_balance(34.9, 39.0, 32.4, 0))

    def test_three_packs_still_works(self):
        b = plugin.analyse_pack_balance(34.0, 40.0, 31.0, 3)
        self.assertIsNotNone(b)
        self.assertEqual(b["packs"], 3)


class TestParsePvStringLabels(unittest.TestCase):
    """_parse_pv_string_labels — the pvStringLabels pref parser (v5.67.0)."""

    def test_blank_pads_pv_names(self):
        out = plugin._parse_pv_string_labels("", 4)
        self.assertEqual([x["label"] for x in out], ["PV1", "PV2", "PV3", "PV4"])
        self.assertTrue(all(x["kwp"] is None for x in out))

    def test_names_with_kwp(self):
        out = plugin._parse_pv_string_labels(
            "South:4.275, East:4.275, West:2.85, NE:2.85", 4)
        self.assertEqual([x["label"] for x in out], ["South", "East", "West", "NE"])
        self.assertEqual([x["kwp"] for x in out], [4.275, 4.275, 2.85, 2.85])

    def test_short_input_pads_and_long_input_trims(self):
        out = plugin._parse_pv_string_labels("South, East", 4)
        self.assertEqual([x["label"] for x in out], ["South", "East", "PV3", "PV4"])
        out = plugin._parse_pv_string_labels("A,B,C,D,E", 2)
        self.assertEqual(len(out), 2)

    def test_junk_kwp_keeps_the_label(self):
        out = plugin._parse_pv_string_labels("South:lots", 1)
        self.assertEqual(out[0]["label"], "South")
        self.assertIsNone(out[0]["kwp"])

    def test_zero_count_returns_empty(self):
        self.assertEqual(plugin._parse_pv_string_labels("South", 0), [])




class TestDashboardAccessControl(unittest.TestCase):
    """v5.75.0 — the dashboard's bind address and token resolution.

    Before this the server bound every interface with no token, so the whole
    energy API sat on the LAN unauthenticated. These pin the replacement: closed
    by default, a stable generated token, and no token leaking into a URL that
    does not need one.
    """

    def _plugin(self, prefs=None, data_dir=None):
        p = object.__new__(plugin.Plugin)
        p.pluginPrefs = prefs if prefs is not None else {}
        p.data_dir = data_dir or _tmpdirs.mkdtemp()
        p.logger = MagicMock()
        return p

    # --- bind address ---

    def test_default_bind_is_loopback(self):
        """A fresh install, with no pref saved, must be closed."""
        p = self._plugin()
        self.assertEqual(p._resolve_dashboard_bind(), plugin.DASHBOARD_BIND_LOOPBACK)

    def test_bind_all_when_explicitly_chosen(self):
        p = self._plugin({"dashboardBind": "all"})
        self.assertEqual(p._resolve_dashboard_bind(), plugin.DASHBOARD_BIND_ALL)

    def test_unrecognised_bind_pref_falls_back_to_loopback(self):
        """Junk in the pref must fail closed, not open."""
        p = self._plugin({"dashboardBind": "banana"})
        self.assertEqual(p._resolve_dashboard_bind(), plugin.DASHBOARD_BIND_LOOPBACK)

    # --- token resolution ---

    def test_token_from_prefs_is_used(self):
        p = self._plugin({"dashboardToken": "  from-prefs  "})
        self.assertEqual(p._resolve_dashboard_token(), "from-prefs")

    def test_indigosecrets_beats_prefs(self):
        p = self._plugin({"dashboardToken": "from-prefs"})
        with patch.object(plugin, "SIGEN_DASHBOARD_TOKEN", "from-secrets"):
            self.assertEqual(p._resolve_dashboard_token(), "from-secrets")

    def test_token_is_generated_and_persisted_when_absent(self):
        data_dir = _tmpdirs.mkdtemp()
        p = self._plugin(data_dir=data_dir)
        token = p._resolve_dashboard_token()
        self.assertTrue(len(token) >= 20, "generated token is too short")
        path = os.path.join(data_dir, "dashboard_token.txt")
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), token)

    def test_generated_token_file_is_owner_only(self):
        data_dir = _tmpdirs.mkdtemp()
        p = self._plugin(data_dir=data_dir)
        p._resolve_dashboard_token()
        mode = os.stat(os.path.join(data_dir, "dashboard_token.txt")).st_mode
        self.assertEqual(mode & 0o077, 0, "token file is readable by others")

    def test_generated_token_is_stable_across_calls(self):
        """A token that changes each call would lock the user out on restart."""
        data_dir = _tmpdirs.mkdtemp()
        first = self._plugin(data_dir=data_dir)._resolve_dashboard_token()
        second = self._plugin(data_dir=data_dir)._resolve_dashboard_token()
        self.assertEqual(first, second)

    def test_blank_token_file_is_replaced_not_returned(self):
        """An empty file must not read as a configured empty token."""
        data_dir = _tmpdirs.mkdtemp()
        with open(os.path.join(data_dir, "dashboard_token.txt"), "w") as handle:
            handle.write("   \n")
        token = self._plugin(data_dir=data_dir)._resolve_dashboard_token()
        self.assertTrue(token.strip(), "blank token file produced a blank token")

    # --- the URL shown in the log ---

    def test_loopback_url_carries_no_token(self):
        """No point putting a secret in a URL that cannot use it."""
        url = self._plugin()._dashboard_url()
        self.assertIn("127.0.0.1", url)
        self.assertNotIn("token=", url)

    def test_all_interfaces_url_carries_the_token(self):
        p = self._plugin({"dashboardBind": "all", "dashboardToken": "abc123"})
        p._resolve_dashboard_host = lambda: "192.168.1.50"
        self.assertIn("token=abc123", p._dashboard_url())


class TestDawnTargetPct(unittest.TestCase):
    """v5.77.0 — one reader for the summer resilience floor.

    Four call sites used to coerce `dawnSocTarget` independently and every one
    fell back to 10, a value the plugin refuses: save-time validation rejects
    anything under 15 and the startup migration raises a stored value below it.
    A fallback of 10 put the floor ON the 10% health cutoff it exists to sit
    above.
    """

    def _plugin(self, prefs):
        p = object.__new__(plugin.Plugin)
        p.pluginPrefs = prefs
        return p

    def test_reads_the_configured_value(self):
        self.assertEqual(self._plugin({"dawnSocTarget": "22"})._dawn_target_pct(), 22)

    def test_absent_pref_falls_back_to_the_enforced_minimum(self):
        """Not 10. 10 is the health floor, not a resilience buffer."""
        self.assertEqual(self._plugin({})._dawn_target_pct(), 15)

    def test_blank_pref_falls_back_to_the_enforced_minimum(self):
        self.assertEqual(self._plugin({"dawnSocTarget": ""})._dawn_target_pct(), 15)

    def test_junk_pref_falls_back_rather_than_raising(self):
        """A ValueError here would abort snapshot building on every tick."""
        self.assertEqual(self._plugin({"dawnSocTarget": "banana"})._dawn_target_pct(), 15)

    def test_fallback_is_never_below_the_health_floor(self):
        """Whatever the fallback becomes, it must stay above the 1% health
        cutoff and above the 10% figure this rule was written to clear."""
        self.assertGreater(self._plugin({})._dawn_target_pct(), 10)


class TestDataDirRefusesANonPath(unittest.TestCase):
    """v5.111.4. `_get_data_dir` joined whatever `getInstallFolderPath()` returned
    onto a path and called `os.makedirs` on the result — so a mocked indigo produced
    a REAL directory named after the mock, inside the plugin bundle.

    Found in the live installed bundle on 20-09-2026: four of them under
    `Contents/Server Plugin/MagicMock/mock.getInstallFolderPath()/<object id>/`,
    dated 12-09-2026 and still there eight days later."""

    def _call_with(self, install_path):
        import tempfile
        stub = plugin.Plugin.__new__(plugin.Plugin)
        with tempfile.TemporaryDirectory() as tmp:
            before = sorted(os.listdir(tmp))
            cwd = os.getcwd()
            os.chdir(tmp)                       # anything relative lands HERE, not the bundle
            try:
                with patch.object(plugin.indigo.server, "getInstallFolderPath",
                                  return_value=install_path):
                    try:
                        return plugin.Plugin._get_data_dir(stub), None, tmp, before
                    except Exception as exc:    # noqa: BLE001
                        return None, exc, tmp, before
            finally:
                os.chdir(cwd)

    def test_a_mock_is_refused_and_creates_nothing(self):
        got, exc, tmp, before = self._call_with(MagicMock())
        self.assertIsNone(got)
        self.assertIsInstance(exc, RuntimeError)
        self.assertIn("not a path", str(exc))
        self.assertEqual(sorted(os.listdir(tmp)) if os.path.isdir(tmp) else before, before,
                         "a directory was created from a mock")

    def test_none_and_blank_are_refused_too(self):
        """The same fault with a plausible real cause: an Indigo that answered None,
        or an empty string, would otherwise silently relocate the plugin's whole
        state — accumulators, logs and the VPP ledger — to a relative path."""
        for bad in (None, "", "   "):
            with self.subTest(bad=bad):
                got, exc, _tmp, _before = self._call_with(bad)
                self.assertIsNone(got)
                self.assertIsInstance(exc, RuntimeError)

    def test_a_real_path_still_works(self):
        """The control arm. Without it this class would pass just as well against a
        method that refused everything."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            stub = plugin.Plugin.__new__(plugin.Plugin)
            with patch.object(plugin.indigo.server, "getInstallFolderPath",
                              return_value=tmp):
                got = plugin.Plugin._get_data_dir(stub)
            self.assertTrue(os.path.isdir(got))
            self.assertEqual(
                got,
                os.path.join(tmp, "Preferences", "Plugins",
                             "com.clives.indigoplugin.sigenergy-energy-manager"))


class TestBankFirstMetrics(unittest.TestCase):
    """v5.79.0: the measurement behind the bank-first export hold.

    None of this touches control — but if it is wrong, the evidence that decides
    whether the hold is free is wrong, and that is worse than no evidence at all.
    """

    class _Manager:
        def __init__(self, shadow_export_kw=None):
            self._shadow_export_kw = shadow_export_kw

        def _calculate_24h_balance(self, snapshot):
            return object()

        def _check_solar_overflow(self, snapshot, balance):
            if self._shadow_export_kw is None:
                return None
            return types.SimpleNamespace(export_kw=self._shadow_export_kw)

    class _Snap:
        def __init__(self, **kw):
            self.now = kw.get("now") or datetime(2026, 8, 31, 7, 12, tzinfo=timezone.utc)
            self.raw_today_kwh = kw.get("raw_today_kwh", 35.6)
            self.solar_overflow_bank_first_max_kwh = kw.get("bank_max", 40.0)
            self.solar_overflow_bank_first_soc = kw.get("bank_soc", 95.0)
            self.max_export_kw = kw.get("max_export_kw", 4.0)
            self.pv_watts = kw.get("pv_watts", 3192)
            self.house_load_watts = kw.get("house_load_watts", 620)

    def _stub(self, forecast=None, inverter=None, shadow_export_kw=None, store=None):
        st = plugin.Plugin.__new__(plugin.Plugin)
        st.store = dict(store or {})
        # forecastDate matches _Snap's default `now` (2026-08-31 local). Without
        # it the latch must refuse to arm — see the two tests below.
        st.latest_forecast_data = dict(forecast if forecast is not None
                                       else {"forecastStatus": "OK", "todayKwh": 35.6,
                                             "forecastDate": "2026-08-31"})
        st.latest_inverter_data = dict(inverter or {})
        st.manager = self._Manager(shadow_export_kw)
        st.logger = logging.getLogger("bankfirst-test")
        st.pluginPrefs = {}
        return st

    @staticmethod
    def _decision(holding=False, gate=95.0, state=None):
        """v5.111.1: `not holding` is two different facts. Left unsaid, a non-holding
        decision here means the gate ran and let the day through, which is what these
        tests were always about; pass state=BANK_FIRST_NOT_ASKED for the other one."""
        if state is None:
            state = plugin.BANK_FIRST_HOLDING if holding else plugin.BANK_FIRST_RELEASED
        return types.SimpleNamespace(bank_first_holding=holding,
                                     bank_first_gate_pct=gate,
                                     bank_first_state=state)

    def _record(self, stub, decision, snap, soc_pct=56.9):
        plugin.Plugin._record_bank_first_metrics(stub, snap, decision, soc_pct)

    # ── the day's first verdict must survive a restart (v5.110.2) ──────────
    def _roundtrip_store(self, store):
        """Save `store` through _save_accumulators_locked and read it back."""
        import json as _j, os as _os, threading as _th
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {}
        # The saver reads the ordinary daily counters too, so start from a
        # complete store and overlay the bank-first state under test.
        base = {
            "pv_daily_kwh": 1.0, "grid_import_daily_kwh": 0.0,
            "grid_export_daily_kwh": 2.0, "home_daily_kwh": 3.0,
            "peak_soc": 90.0, "min_soc": 40.0, "today_date": "2026-08-31",
            "pv_lifetime_start_kwh": 100.0, "import_lifetime_start_kwh": 10.0,
            "export_lifetime_start_kwh": 20.0,
        }
        base.update(store)
        p.store       = base
        p._state_lock = _th.RLock()
        p._save_home_profile = MagicMock()
        path = _os.path.join(_tmpdirs.mkdtemp(), "accumulators.json")
        p._save_accumulators_locked(path)
        with open(path, encoding="utf-8") as fh:
            return _j.load(fh)

    def test_every_bank_first_key_the_plugin_seeds_is_persisted(self):
        """A restart must not lose any part of the bank-first day state.

        GENERIC on purpose: the key set comes from the plugin's own seeding, so a
        key added to it later is covered here without anyone remembering to. That
        is the gap this test exists for — v5.106.0 added the first-classification
        trio to the seed, the reset, the setter and the RESTORE, and missed only
        the save, so every restart silently re-stamped the day's opening verdict
        with the current time and the current forecast.
        """
        st = self._stub()
        self._record(st, self._decision(), self._Snap())
        keys = sorted(k for k in st.store if k.startswith("bank_first_"))
        self.assertGreater(len(keys), 10, "the seeding did not run")

        # Distinctive values, so a key written as its default still counts as lost.
        marked = {}
        for i, k in enumerate(keys):
            v = st.store[k]
            marked[k] = (f"mark{i}" if isinstance(v, str) or v is None
                         else (not v) if isinstance(v, bool)
                         else v + 17)
        st.store.update(marked)

        saved = self._roundtrip_store(st.store)
        missing = [k for k in keys if k not in saved]
        self.assertEqual(missing, [], f"not persisted, so a restart loses them: {missing}")
        wrong = {k: (marked[k], saved[k]) for k in keys if saved[k] != marked[k]}
        self.assertEqual(wrong, {}, f"persisted with the wrong value: {wrong}")

    def test_the_first_classification_survives_a_restart(self):
        """The live fault: 15-Sep-2026 filed 15:50 and 17-Sep 19:03 as the day's
        first classification. Both were simply the first evaluation after a
        restart, not the morning verdict that governed the day."""
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 37.4,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=37.4))
        self.assertEqual(st.store["bank_first_first_class_kwh"], 37.4)
        opening = st.store["bank_first_first_class_local"]

        saved = self._roundtrip_store(st.store)
        for k in ("bank_first_first_class_kwh", "bank_first_first_class_small",
                  "bank_first_first_class_local", "bank_first_promoted_local"):
            self.assertIn(k, saved, f"{k} is lost on every restart")
        self.assertEqual(saved["bank_first_first_class_kwh"], 37.4)
        self.assertEqual(saved["bank_first_first_class_local"], opening)

        # And a restart must not let a later, drifted forecast re-stamp it.
        revived = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 39.9,
                                       "forecastDate": "2026-08-31"},
                             store=saved)
        self._record(revived, self._decision(), self._Snap(raw_today_kwh=39.9))
        self.assertEqual(revived.store["bank_first_first_class_kwh"], 37.4,
                         "the afternoon forecast overwrote the morning verdict")
        self.assertEqual(revived.store["bank_first_first_class_local"], opening)

    # ── promotion hysteresis (v5.106.0) ────────────────────────────────────
    def _reclassify(self, first_kwh, then_kwh, bank_max=40.0):
        """Latch the day from `first_kwh`, then feed it `then_kwh`. Returns the latch."""
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": first_kwh,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=first_kwh,
                                                      bank_max=bank_max))
        st.latest_forecast_data["todayKwh"] = then_kwh
        self._record(st, self._decision(), self._Snap(raw_today_kwh=then_kwh,
                                                      bank_max=bank_max))
        return st.store["bank_first_small_latched"]

    def test_a_small_day_is_not_promoted_by_a_forecast_wobble(self):
        """The live fault of 14-Sep-2026, replayed.

        Armed SMALL at 08:00 on a raw 37.4 kWh. The 08:50 fetch read 40.7, which
        cleared the 40.0 threshold by 0.7 and released the hold at 08:52. The day
        delivered 36.43 kWh — below even the pre-jump figure — exported 14.9 kWh
        between 09:30 and 15:00 and peaked at 90.3% against a 95% target.

        0.7 kWh is well inside the forecast's own morning wander (median 5.7 kWh
        over 10-15 Sep 2026), so it is noise and must not release anything.
        """
        self.assertTrue(self._reclassify(37.4, 40.7),
                        "a 0.7 kWh overshoot is noise, not a revision")

    def test_a_real_revision_still_promotes_the_day(self):
        """The live fault of 04-Sep-2026 must stay fixed.

        The overnight fetch read 31.0 kWh and armed the day SMALL; it was later
        revised to 46.0, a genuinely big day that spent 101 minutes clipping at
        the DNO cap with the battery full. 46.0 clears 40.0 + 5.0, so it still
        promotes — the margin buys the wobble case without reopening this one.
        """
        self.assertFalse(self._reclassify(31.0, 46.0),
                         "a 6 kWh revision is a revision and must release export")

    def test_promotion_needs_the_whole_margin_not_part_of_it(self):
        self.assertTrue(self._reclassify(37.4, 44.9))     # 4.9 over — still held
        self.assertFalse(self._reclassify(37.4, 45.0))    # 5.0 over — released

    def test_the_first_classification_of_the_day_is_kept(self):
        """v5.106.0. The record must carry the verdict that governed the morning.

        On 14-Sep-2026 the day was classified SMALL at 08:00 on a raw 37.4 kWh
        and promoted at 08:52. The daily record filed it as
        `classified_small: false, classified_from_kwh: 41.3` — the latch and the
        forecast as they stood at 23:59, neither of which decided anything.
        """
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 37.4,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=37.4))
        st.latest_forecast_data["todayKwh"] = 46.0
        self._record(st, self._decision(), self._Snap(raw_today_kwh=46.0))

        self.assertTrue(st.store["bank_first_first_class_small"])
        self.assertAlmostEqual(st.store["bank_first_first_class_kwh"], 37.4)
        self.assertFalse(st.store["bank_first_small_latched"])   # promoted, correctly
        self.assertTrue(st.store["bank_first_promoted_local"])   # and the time is kept

    def test_the_latch_records_the_forecast_it_was_set_from(self):
        """v5.111.3. The opening log line reads this, so it must be the figure the
        latch in force was actually reached through."""
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 37.4,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=37.4))
        self.assertAlmostEqual(st.store["bank_first_latched_small_kwh"], 37.4)
        self.assertTrue(st.store["bank_first_latched_small_local"])

        # A later wobble that does not clear the margin leaves the latch alone, so
        # it must leave the figure behind the latch alone too.
        st.latest_forecast_data["todayKwh"] = 40.7
        self._record(st, self._decision(), self._Snap(raw_today_kwh=40.7))
        self.assertTrue(st.store["bank_first_small_latched"])
        self.assertAlmostEqual(st.store["bank_first_latched_small_kwh"], 37.4,
                               msg="a wobble restamped the figure the hold rests on")

    def test_a_demotion_restamps_the_figure_the_hold_rests_on(self):
        """Why this is not the first classification of the day. A day that opens BIG
        and is demoted has a first-classification figure ABOVE the threshold — print
        that beside "below the threshold" and the sentence is false in the other
        direction. The transition is what the hold rests on."""
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 41.0,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=41.0))
        self.assertFalse(st.store["bank_first_small_latched"])
        self.assertIsNone(st.store["bank_first_latched_small_kwh"],
                          "a big day has no small latch to describe")

        st.latest_forecast_data["todayKwh"] = 39.9
        self._record(st, self._decision(), self._Snap(raw_today_kwh=39.9))
        self.assertTrue(st.store["bank_first_small_latched"])
        self.assertAlmostEqual(st.store["bank_first_latched_small_kwh"], 39.9)
        self.assertAlmostEqual(st.store["bank_first_first_class_kwh"], 41.0,
                               msg="the day's first verdict is a separate record")

    def test_a_day_that_goes_small_big_then_small_again_follows_the_latest_latch(self):
        """The case that separates this field from the day's first classification.

        Found by mutating the setter to stamp once a day: the demotion test alone
        could not tell the two apart, because the day it uses opens big and so has
        no earlier small latch to keep. Small at 37.4, promoted at 46.0, demoted
        again at 39.9 — the hold now in force was reached through 39.9, and a line
        quoting 37.4 describes a hold that ended hours earlier.
        """
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 37.4,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=37.4))
        self.assertAlmostEqual(st.store["bank_first_latched_small_kwh"], 37.4)

        st.latest_forecast_data["todayKwh"] = 46.0          # a genuine revision
        self._record(st, self._decision(), self._Snap(raw_today_kwh=46.0))
        self.assertFalse(st.store["bank_first_small_latched"])

        st.latest_forecast_data["todayKwh"] = 39.9          # and back down
        self._record(st, self._decision(), self._Snap(raw_today_kwh=39.9))
        self.assertTrue(st.store["bank_first_small_latched"])
        self.assertAlmostEqual(st.store["bank_first_latched_small_kwh"], 39.9,
                               msg="the line would describe a hold that already ended")

    def test_a_day_never_promoted_records_no_promotion_time(self):
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 37.4,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=37.4))
        st.latest_forecast_data["todayKwh"] = 40.7        # the 14-Sep wobble
        self._record(st, self._decision(), self._Snap(raw_today_kwh=40.7))

        self.assertTrue(st.store["bank_first_small_latched"])
        self.assertEqual(st.store["bank_first_promoted_local"], "")

    def test_demotion_to_small_stays_immediate(self):
        """One-sided by design: holding export back is the cheap error."""
        self.assertTrue(self._reclassify(41.0, 39.9),
                        "a big day falling below the threshold must hold at once")

    def test_the_margin_scales_with_the_configured_threshold(self):
        # Threshold 45 -> promotion at 50, so 47.0 must not release.
        self.assertTrue(self._reclassify(37.4, 47.0, bank_max=45.0))
        self.assertFalse(self._reclassify(37.4, 50.0, bank_max=45.0))

    # ── the day latch ──────────────────────────────────────────────────────
    def test_a_complete_forecast_below_the_threshold_latches_the_day_small(self):
        st = self._stub()
        self._record(st, self._decision(), self._Snap())
        self.assertTrue(st.store["bank_first_small_latched"])

    def test_a_forecast_for_yesterday_does_not_latch_today(self):
        """The live fault of 04-Sep-2026.

        Between local midnight and the first fetch of the new day,
        latest_forecast_data still holds YESTERDAY's totals while today_str has
        already rolled. The latch armed from the previous day's 31.0 kWh and, being
        one-way, could never be cleared by the 45.3 kWh forecast that arrived an hour
        later — so a day well above the 40 kWh exemption was held for 4h18m and
        7.2 kWh of export was withheld. The log line even said "45.3 kWh is below the
        40.0 kWh cap-saturation threshold" and nobody read it closely enough.
        """
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 31.0,
                                  "forecastDate": "2026-08-30"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=31.0))
        self.assertFalse(st.store["bank_first_small_latched"])

    def test_a_forecast_with_no_date_does_not_latch(self):
        """A dict with no forecastDate cannot say which day it describes, and an
        unknown day must not classify one. Belt and braces for an older cache file
        restored from disk by a version that predates the stamp."""
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 31.0})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=31.0))
        self.assertFalse(st.store["bank_first_small_latched"])

    def test_a_partial_forecast_does_not_latch(self):
        """Reading low is exactly when you want to keep the units — but a degraded
        reading must not LOCK the day, or one bad fetch decides the afternoon."""
        st = self._stub(forecast={"forecastStatus": "Partial 3/4", "todayKwh": 12.0})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=12.0))
        self.assertFalse(st.store["bank_first_small_latched"])

    def test_a_missing_forecast_does_not_latch(self):
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 0.0})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=0.0))
        self.assertFalse(st.store["bank_first_small_latched"])

    def test_a_big_day_does_not_latch(self):
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 55.0})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=55.0))
        self.assertFalse(st.store["bank_first_small_latched"])

    def test_a_later_complete_forecast_above_the_threshold_clears_the_classification(self):
        """The live fault of 04-Sep-2026, and the one this fix closes.

        A day whose first post-midnight fetch read 31.0 kWh (small) was later
        revised to 46.0 kWh by a fresh, COMPLETE fetch for the SAME day. The old
        one-way-to-small latch could never clear once armed, so the day stayed
        "small" for its whole length and cost 101 minutes of clipped solar. The
        classification now tracks whichever complete fetch is freshest, so a
        genuinely big day stops being held the moment the forecast says so.
        """
        st = self._stub(store={"bank_first_small_latched": True,
                                "bank_first_latch_date": "2026-08-31"},
                        forecast={"forecastStatus": "OK", "todayKwh": 46.0,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=46.0))
        self.assertFalse(st.store["bank_first_small_latched"])

    def test_a_later_complete_forecast_below_the_threshold_arms_it_mid_day(self):
        """The mirror case: a day that opened big and is later revised down past
        the threshold must be classified small from that point on — not just on
        the very first evaluation of the day, or the fix above only half works."""
        st = self._stub(store={"bank_first_small_latched": False,
                                "bank_first_latch_date": "2026-08-31"},
                        forecast={"forecastStatus": "OK", "todayKwh": 22.0,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=22.0))
        self.assertTrue(st.store["bank_first_small_latched"])

    def test_a_partial_forecast_does_not_clear_an_already_small_day(self):
        """A degraded fetch must change nothing — including standing DOWN a real
        small-day classification, which a naive "always re-derive" fix would do
        if it did not also gate on forecastStatus being complete."""
        st = self._stub(store={"bank_first_small_latched": True,
                                "bank_first_latch_date": "2026-08-31"},
                        forecast={"forecastStatus": "Partial 3/4", "todayKwh": 55.0,
                                  "forecastDate": "2026-08-31"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=55.0))
        self.assertTrue(st.store["bank_first_small_latched"])

    def test_a_wrong_day_forecast_does_not_clear_an_already_small_day(self):
        """Same protection, wrong-date shape — a leftover forecast for a
        different day must not be allowed to un-classify today just because it
        happens to read big."""
        st = self._stub(store={"bank_first_small_latched": True,
                                "bank_first_latch_date": "2026-08-31"},
                        forecast={"forecastStatus": "OK", "todayKwh": 55.0,
                                  "forecastDate": "2026-08-30"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=55.0))
        self.assertTrue(st.store["bank_first_small_latched"])

    def test_the_latch_clears_on_a_new_local_day(self):
        st = self._stub(forecast={"forecastStatus": "OK", "todayKwh": 55.0},
                        store={"bank_first_small_latched": True,
                               "bank_first_latch_date": "2026-08-30"})
        self._record(st, self._decision(), self._Snap(raw_today_kwh=55.0))
        self.assertFalse(st.store["bank_first_small_latched"])

    # ── counting the hold ──────────────────────────────────────────────────
    def test_a_held_minute_is_counted_and_stamped(self):
        st = self._stub(shadow_export_kw=1.59)
        self._record(st, self._decision(holding=True), self._Snap())
        self.assertEqual(st.store["bank_first_blocked_samples"], 1)
        self.assertEqual(st.store["bank_first_first_block_local"], "08:12")
        self.assertAlmostEqual(st.store["bank_first_withheld_kwh"], 1.59 / 60.0, places=6)

    def test_the_withheld_figure_comes_from_the_legacy_arm(self):
        """The counterfactual is the same gate with one scalar changed, so any
        divergence is the gate under test and nothing else."""
        st = self._stub(shadow_export_kw=None)
        self._record(st, self._decision(holding=True), self._Snap())
        self.assertEqual(st.store["bank_first_blocked_samples"], 1)
        self.assertEqual(st.store["bank_first_withheld_kwh"], 0.0)

    def test_the_release_is_stamped_once_the_hold_lifts(self):
        st = self._stub(store={"bank_first_blocked_samples": 300})
        self._record(st, self._decision(holding=False), self._Snap(), soc_pct=95.1)
        self.assertEqual(st.store["bank_first_released_local"], "08:12")

    def test_an_earlier_gate_refusing_does_not_stamp_a_release(self):
        """19-09-2026, live. The hold engaged at 08:30 with SOC 36% against a 95%
        gate; one tick later the PHYSICS gate refused, so bank-first was never
        consulted. The old two-state read stamped released_local as 08:31 on a day
        that peaked at 79% and exported nothing before 16:00 — and the four-week
        review reads this field."""
        st = self._stub(store={"bank_first_blocked_samples": 1})
        self._record(st, self._decision(holding=False,
                                        state=plugin.BANK_FIRST_NOT_ASKED),
                     self._Snap(), soc_pct=36.0)
        self.assertFalse(st.store.get("bank_first_released_local"))

    def test_a_genuine_release_after_a_not_asked_gap_is_still_stamped(self):
        """The other half, and the reason this is not just a suppression: the stamp
        must survive the gap and land on the real release."""
        st = self._stub(store={"bank_first_blocked_samples": 1})
        self._record(st, self._decision(holding=False,
                                        state=plugin.BANK_FIRST_NOT_ASKED),
                     self._Snap(), soc_pct=36.0)
        self._record(st, self._decision(holding=False), self._Snap(), soc_pct=95.2)
        self.assertEqual(st.store["bank_first_released_local"], "08:12")

    def test_a_day_that_never_held_gets_no_release_stamp(self):
        st = self._stub()
        self._record(st, self._decision(holding=False), self._Snap())
        self.assertFalse(st.store.get("bank_first_released_local"))

    # ── the measured cost ──────────────────────────────────────────────────
    def test_the_clip_boundary_needs_all_three_conditions(self):
        """Export pinned at the cap, the battery no longer taking anything, and the
        battery high enough that it is the battery that stopped taking it. Any one
        relaxed and a windy evening reads as clipping."""
        pinned = {"gridPowerWatts": -3950, "batteryPowerWatts": 50, "batterySoc": 99.0}
        carrying = self._Snap(pv_watts=5000, house_load_watts=620)
        st = self._stub(inverter=pinned)
        self._record(st, self._decision(), carrying, soc_pct=99.0)
        self.assertEqual(st.store["bank_first_clip_boundary_min"], 1)

        for relaxed, soc in ((dict(pinned, gridPowerWatts=-2000), 99.0),
                             (dict(pinned, batteryPowerWatts=1500), 99.0),
                             (dict(pinned), 96.0)):
            with self.subTest(inverter=relaxed, soc=soc):
                st = self._stub(inverter=relaxed)
                self._record(st, self._decision(), carrying, soc_pct=soc)
                self.assertEqual(st.store["bank_first_clip_boundary_min"], 0)

    def test_the_clip_boundary_ignores_a_discharging_battery(self):
        """Flux peak export at 16:00 and Axle VPP run the battery DISCHARGING (batt_w
        negative, charge positive) while export sits at the cap and SOC is high. The
        old `batt_w < 200` test counted every one of those minutes as clipping."""
        for batt_w in (-3000, -250):
            with self.subTest(batt_w=batt_w):
                st = self._stub(inverter={"gridPowerWatts": -3950,
                                          "batteryPowerWatts": batt_w,
                                          "batterySoc": 98.0})
                self._record(st, self._decision(),
                             self._Snap(pv_watts=1000, house_load_watts=500),
                             soc_pct=98.0)
                self.assertEqual(st.store["bank_first_clip_boundary_min"], 0)

    def test_the_clip_boundary_ignores_a_discharging_battery_even_with_pv_covering(self):
        """The battery bound must stand on its own: a slow discharge with PV covering
        house plus export (so the PV cross-check passes) is still not clipping."""
        st = self._stub(inverter={"gridPowerWatts": -3950, "batteryPowerWatts": -250,
                                  "batterySoc": 98.0})
        self._record(st, self._decision(),
                     self._Snap(pv_watts=5000, house_load_watts=600), soc_pct=98.0)
        self.assertEqual(st.store["bank_first_clip_boundary_min"], 0)

    def test_the_clip_boundary_counts_an_idle_battery_with_the_array_carrying_export(self):
        st = self._stub(inverter={"gridPowerWatts": -3950, "batteryPowerWatts": 0,
                                  "batterySoc": 98.0})
        self._record(st, self._decision(),
                     self._Snap(pv_watts=5000, house_load_watts=600), soc_pct=98.0)
        self.assertEqual(st.store["bank_first_clip_boundary_min"], 1)

    def test_the_clip_boundary_needs_the_array_to_cover_house_and_export(self):
        """Idle battery, export at the cap, but PV below house + export - 300: the
        export is coming from somewhere else, so the array is not being clipped."""
        st = self._stub(inverter={"gridPowerWatts": -3950, "batteryPowerWatts": 0,
                                  "batterySoc": 98.0})
        self._record(st, self._decision(),
                     self._Snap(pv_watts=3000, house_load_watts=600), soc_pct=98.0)
        self.assertEqual(st.store["bank_first_clip_boundary_min"], 0)

    def test_arming_counts_measured_surplus_not_forecast(self):
        st = self._stub()
        self._record(st, self._decision(), self._Snap(pv_watts=5000, house_load_watts=600))
        self.assertEqual(st.store["bank_first_arm_minutes"], 1)
        self.assertEqual(st.store["bank_first_first_arm_local"], "08:12")

        st = self._stub()
        self._record(st, self._decision(), self._Snap(pv_watts=3192, house_load_watts=620))
        self.assertEqual(st.store["bank_first_arm_minutes"], 0)

    def test_the_soc_minute_counters_move_at_their_thresholds(self):
        st = self._stub()
        self._record(st, self._decision(), self._Snap(), soc_pct=95.0)
        self.assertEqual(st.store["bank_first_minutes_soc_ge_95"], 1)
        self.assertEqual(st.store["bank_first_minutes_soc_ge_99"], 0)
        self._record(st, self._decision(), self._Snap(), soc_pct=99.0)
        self.assertEqual(st.store["bank_first_minutes_soc_ge_95"], 2)
        self.assertEqual(st.store["bank_first_minutes_soc_ge_99"], 1)

    def test_measurement_never_raises_into_the_control_path(self):
        """Analysis must be invisible to control. A broken input logs at debug and
        the tick continues."""
        st = self._stub()
        st.latest_inverter_data = {"gridPowerWatts": "not-a-number"}
        try:
            self._record(st, self._decision(), self._Snap())
        except Exception as exc:  # pragma: no cover - the point of the test
            self.fail(f"metrics raised into the control path: {exc!r}")

    # ── the snapshot must carry the RAW forecast ───────────────────────────
    def test_the_snapshot_reads_todayKwh_not_correctedTodayKwh(self):
        """The most damaging plausible mistake in this change. correctedTodayKwh is
        raw x band factor, and that factor reaches ~1.2 around 30 kWh — feeding it to
        a raw-calibrated 40 kWh threshold would move the gate by a fifth, silently.
        Read off the source because building a full snapshot needs the whole plugin.
        """
        import ast
        import _plugin_source
        tree = _plugin_source.plugin_tree()
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "raw_today_kwh":
                found.append(ast.dump(node.value))
        self.assertTrue(found, "raw_today_kwh is never populated on the snapshot")
        for dumped in found:
            # 5.153.0: read through open_sky_today_kwh, which gives the raw
            # figure with nothing in the sun's way (todayKwh itself where the
            # forecast has no shade grid) and never the corrected one. Its own
            # behaviour is pinned in test_solar_shade.test_reading_the_open_sky_day.
            self.assertIn("'open_sky_today_kwh'", dumped)
            self.assertIn("'latest_forecast_data'", dumped)
            self.assertNotIn("correctedTodayKwh", dumped)


class TestBankFirstLogging(unittest.TestCase):
    """The hold must announce itself. _log_manager_decision returns early when the
    action has not changed, and a hold does not change the action — so without its
    own log pair the whole feature would be silent, and an absence always reads as
    a fault."""

    def _stub(self, store=None, prefs=None):
        st = plugin.Plugin.__new__(plugin.Plugin)
        st.store = dict(store or {})
        st.logger = logging.getLogger("bankfirst-log-test")
        st.pluginPrefs = dict(prefs or {})
        return st

    class _Snap:
        now = datetime(2026, 8, 31, 7, 12, tzinfo=timezone.utc)
        raw_today_kwh = 35.6
        solar_overflow_bank_first_max_kwh = 40.0
        max_export_kw = 4.0

    @staticmethod
    def _decision(holding, gate=95.0, state=None):
        """See the note on the twin of this in TestBankFirstMetrics: an unstated
        state means the gate genuinely ran."""
        if state is None:
            state = plugin.BANK_FIRST_HOLDING if holding else plugin.BANK_FIRST_RELEASED
        return types.SimpleNamespace(bank_first_holding=holding,
                                     bank_first_gate_pct=gate,
                                     bank_first_state=state)

    def _log(self, stub, holding, soc=56.9, state=None):
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_bank_first(
                stub, self._decision(holding, state=state), self._Snap(), soc)
        return [c.args[0] for c in logged.call_args_list]

    # ── the opening line must quote the figure that DECIDED the day ────────
    @staticmethod
    def _quoted_figures(line):
        """Pull (forecast, threshold) out of the opening sentence.

        Read back from the rendered line rather than from the store, because the
        fault of 20-09-2026 was entirely in the rendering — every stored value
        involved was correct.
        """
        import re as _re
        fc = _re.search(r"forecast was ([\d.]+) kWh", line)
        th = _re.search(r"([\d.]+) kWh cap-saturation threshold", line)
        return (float(fc.group(1)) if fc else None,
                float(th.group(1)) if th else None)

    def test_the_opening_line_quotes_the_forecast_the_day_was_classified_on(self):
        """Live on 20-09-2026 this line read "today's forecast 40.5 kWh is below the
        40.0 kWh cap-saturation threshold" — a sentence a reader can see is false.
        The day was classified small at 00:05 on 39.9 kWh; the forecast had drifted
        up by the time the hold engaged at 08:00, and the line printed the drifted
        one against the verdict the old one had reached."""
        st = self._stub(store={"bank_first_latched_small_kwh":   39.9,
                               "bank_first_latched_small_local": "00:05"})
        snap = self._Snap()
        snap.raw_today_kwh = 40.5              # the live forecast, now above the gate
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_bank_first(st, self._decision(True), snap, 34.6)
        line = logged.call_args_list[0].args[0]

        self.assertIn("39.9 kWh", line)
        self.assertNotIn("40.5", line, "the live forecast is not what decided anything")
        self.assertIn("00:05", line, "a figure without its time cannot be checked")

    def test_the_opening_line_never_states_a_falsehood_about_the_threshold(self):
        """The property, not the wording: whatever figure the sentence quotes must
        actually be below the threshold the same sentence quotes. This is what the
        20-09-2026 line failed, and it fails for any future rewording too."""
        st = self._stub(store={"bank_first_latched_small_kwh":   39.9,
                               "bank_first_latched_small_local": "00:05"})
        snap = self._Snap()
        snap.raw_today_kwh = 40.5
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_bank_first(st, self._decision(True), snap, 34.6)
        forecast, threshold = self._quoted_figures(logged.call_args_list[0].args[0])

        self.assertIsNotNone(threshold, "the line stopped naming its threshold")
        self.assertIsNotNone(forecast, "the line stopped naming a forecast")
        self.assertLess(forecast, threshold,
                        "the line claims a forecast is below a threshold it exceeds")

    def test_a_missing_classified_forecast_prints_no_figure_rather_than_a_wrong_one(self):
        """An accumulators file written before v5.111.3 restores a latch with no
        figure behind it. No number is a poorer line; a number that was never the
        one consulted is a false one."""
        st = self._stub()
        snap = self._Snap()
        snap.raw_today_kwh = 40.5
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_bank_first(st, self._decision(True), snap, 34.6)
        line = logged.call_args_list[0].args[0]

        self.assertIn("Banking first", line)
        self.assertIn("cap-saturation threshold", line)
        self.assertNotIn("40.5", line)
        self.assertIsNone(self._quoted_figures(line)[0])

    def test_the_hold_is_logged_once_per_day(self):
        st = self._stub()
        first = self._log(st, holding=True)
        self.assertEqual(len(first), 1)
        self.assertIn("Banking first", first[0])
        self.assertEqual(self._log(st, holding=True), [],
                         "a second held tick must not log again")

    def test_the_release_is_logged_once(self):
        st = self._stub()
        self._log(st, holding=True)
        st.store["bank_first_blocked_samples"] = 329
        st.store["bank_first_withheld_kwh"] = 6.21
        released = self._log(st, holding=False, soc=95.1)
        self.assertEqual(len(released), 1)
        self.assertIn("Bank-first satisfied", released[0])
        self.assertIn("5h29m", released[0])
        self.assertEqual(self._log(st, holding=False, soc=95.4), [])

    def test_an_earlier_gate_refusing_is_not_a_release(self):
        """The line this whole change exists for. Live on 19-09-2026 it read
        "Bank-first satisfied at 08:31 — SOC 36.0%, export handed back to the overflow
        gate" on a day where nothing was handed back and nothing was exported."""
        st = self._stub()
        self._log(st, holding=True)
        st.store["bank_first_blocked_samples"] = 1
        self.assertEqual(
            self._log(st, holding=False, soc=36.0,
                      state=plugin.BANK_FIRST_NOT_ASKED), [])

    def test_the_real_release_still_lands_after_a_not_asked_gap(self):
        """Suppressing the wrong line must not swallow the right one. The latch is
        spent only by a release that actually happened."""
        st = self._stub()
        self._log(st, holding=True)
        st.store["bank_first_blocked_samples"] = 329
        st.store["bank_first_withheld_kwh"]    = 6.21
        self._log(st, holding=False, soc=36.0, state=plugin.BANK_FIRST_NOT_ASKED)
        released = self._log(st, holding=False, soc=95.1)
        self.assertEqual(len(released), 1)
        self.assertIn("Bank-first satisfied", released[0])
        self.assertIn("95.1%", released[0])

    def test_a_day_that_never_held_logs_nothing(self):
        self.assertEqual(self._log(self._stub(), holding=False), [])

    def test_the_setting_is_announced_and_names_the_kill_switch(self):
        st = self._stub(prefs={"solarOverflowBankFirstMaxKwh": "40",
                               "solarOverflowBankFirstSoc": "95"})
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_bank_first_setting(st)
        msg = logged.call_args_list[0].args[0]
        self.assertIn("ON", msg)
        self.assertIn("95%", msg)
        self.assertIn("40.0 kWh", msg)
        self.assertIn("set the threshold to 0 to disable", msg)

    def test_a_zero_threshold_announces_itself_as_off(self):
        st = self._stub(prefs={"solarOverflowBankFirstMaxKwh": "0"})
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_bank_first_setting(st)
        self.assertIn("OFF", logged.call_args_list[0].args[0])

    def test_at_startup_the_setting_is_not_announced_but_a_bad_one_warns(self):
        """5.147.6: the ON/OFF line came back at every start."""
        for prefs in ({"solarOverflowBankFirstMaxKwh": "40"},
                      {"solarOverflowBankFirstMaxKwh": "0"}):
            with patch.object(plugin, "log") as logged:
                plugin.Plugin._log_bank_first_setting(self._stub(prefs=prefs),
                                                      at_startup=True)
            logged.assert_not_called()
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_bank_first_setting(
                self._stub(prefs={"solarOverflowBankFirstMaxKwh": "500"}), at_startup=True)
        self.assertEqual([c.kwargs.get("level") for c in logged.call_args_list], ["WARNING"])

    def test_at_startup_the_armed_settings_are_not_announced(self):
        """5.147.7: Saving Sessions and Happy Hour "is ON" came back at every
        start; a Happy Hour mismatch is a fault and still warns."""
        on = {"savingSessionAutoJoin": True, "happyHourAutoBook": True,
              "happyHourImport": True}
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_saving_session_auto_join_setting(
                self._stub(prefs=on), at_startup=True)
        logged.assert_not_called()
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_saving_session_auto_join_setting(self._stub(prefs=on))
        self.assertEqual(logged.call_count, 2)
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_saving_session_auto_join_setting(
                self._stub(prefs=dict(on, happyHourImport=False)), at_startup=True)
        self.assertEqual([c.kwargs.get("level") for c in logged.call_args_list], ["WARNING"])

    def test_an_absurd_threshold_warns(self):
        st = self._stub(prefs={"solarOverflowBankFirstMaxKwh": "500"})
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._log_bank_first_setting(st)
        levels = [c.kwargs.get("level") for c in logged.call_args_list]
        self.assertIn("WARNING", levels)


class TestHappyHourAlertBody(unittest.TestCase):
    """What the alert SAYS, given what the reader can actually do about it.

    Written after 03-Sep-2026, when four pushes went out telling CliveS to "opt in
    to earn" on four Happy Hour slots his token balance could not pay for. The
    advice was impossible to act on, so the four interruptions bought nothing. The
    rule these tests hold down: never instruct someone to do what they cannot do,
    and never report an UNKNOWN balance as if it were a known zero.
    """

    def _p(self, tokens, need=2, import_on=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"happy_hour_tokens": tokens}
        p.pluginPrefs = {"happyHourTokensRequired": need,
                         "happyHourImport": import_on}
        return p

    def _ev(self, joined=False, capacity="AVAILABLE"):
        return {"joined": joined, "capacity": capacity,
                "direction": "WEEKEND_HAPPY_HOUR"}

    def test_a_low_balance_is_reported_but_never_becomes_a_refusal(self):
        """The balance is INFORMATION, not a verdict.

        Measured 03-Sep-2026: the API reported tokenBalance=1 while the Octopus app
        showed 0. A documented field can disagree with the vendor's own UI, and the
        UI decides what the account may do. So a low count must never produce
        "you cannot book this" — a wrong refusal talks the owner out of a free hour
        he was entitled to, which is far worse than a redundant nudge.
        """
        body = self._p(1)._happy_hour_alert_body("Sun 06 Sep, 11:00-12:00", 1.0, self._ev())
        self.assertIn("1 of the 2 tokens", body)
        self.assertNotIn("cannot be booked", body.lower())
        self.assertIn("check the app", body.lower())

    def test_the_number_is_attributed_to_octopus_not_asserted_as_fact(self):
        """It disagreed with the app once, so it is never stated in our own voice."""
        for tokens in (1, 2):
            body = self._p(tokens)._happy_hour_alert_body("Sun", 1.0, self._ev())
            self.assertIn("Octopus's API reports", body)
            self.assertNotIn(f"You have {tokens}", body)

    def test_enough_tokens_does_tell_him_to_book(self):
        body = self._p(2)._happy_hour_alert_body("Sun 06 Sep, 11:00-12:00", 1.0, self._ev())
        self.assertIn("book it", body.lower())
        self.assertNotIn("cannot be booked", body)

    def test_an_unknown_balance_is_never_reported_as_zero(self):
        """None means NOT REPORTED. Saying "you have 0 tokens" would be a claim the
        API never made, and it is the exact shape of the absent-state bug."""
        body = self._p(None)._happy_hour_alert_body("Sun", 1.0, self._ev())
        self.assertNotIn("0 of the", body)
        self.assertNotIn("0 tokens", body)
        self.assertIn("if you have the tokens", body)
        self.assertNotIn("cannot be booked", body.lower())

    def test_a_full_slot_is_not_offered_however_many_tokens_are_held(self):
        body = self._p(99)._happy_hour_alert_body("Sun", 1.0, self._ev(capacity="FULL"))
        self.assertIn("full", body.lower())
        self.assertNotIn("book it", body.lower())

    def test_an_already_booked_slot_says_the_battery_will_charge(self):
        body = self._p(0)._happy_hour_alert_body("Sun", 1.0, self._ev(joined=True))
        self.assertIn("BOOKED", body)
        self.assertIn("grid-charge", body)

    def test_a_booked_slot_with_the_feature_OFF_says_it_will_not_charge(self):
        """The worst silent outcome: booked, free power waiting, and the plugin
        sitting it out because a checkbox is unticked. Say so at booking time."""
        body = self._p(0, import_on=False)._happy_hour_alert_body("Sun", 1.0, self._ev(joined=True))
        self.assertIn("BOOKED", body)
        self.assertIn("switched off", body)

    def test_zero_required_stops_the_token_wording_entirely(self):
        body = self._p(0, need=0)._happy_hour_alert_body("Sun", 1.0, self._ev())
        self.assertNotIn("tokens needed", body)

    def test_a_junk_required_pref_falls_back_rather_than_raising(self):
        p = self._p(1, need="")
        self.assertEqual(p._happy_hour_tokens_required(), 2)
        p.pluginPrefs["happyHourTokensRequired"] = "not a number"
        self.assertEqual(p._happy_hour_tokens_required(), 2)


class TestFitPushoverBody(unittest.TestCase):
    """_fit_pushover_body: Pushover truncates silently above 1024 characters, so
    a body that outgrows the cap loses its end mid-sentence with nothing to say
    so. The VPP summary walked into exactly that the day its headline was
    rewritten into plain English — 1062 characters, and the casualty would have
    been the last line of the Ask Claude prompt."""

    TAIL = ["", "-- Ask Claude --", "read the file"]

    def test_a_short_body_is_left_exactly_alone(self):
        body = plugin._fit_pushover_body(["money"], ["detail"], self.TAIL)
        self.assertEqual(body, "money\ndetail\n\n-- Ask Claude --\nread the file")
        self.assertNotIn("in the file below", body)

    def test_an_oversized_body_sheds_optional_lines_from_the_bottom(self):
        essential = ["E" * 200]
        optional  = ["first " + "a" * 300, "second " + "b" * 300, "third " + "c" * 300]
        body = plugin._fit_pushover_body(essential, optional, self.TAIL)
        self.assertLessEqual(len(body), plugin.PUSHOVER_BODY_CAP)
        self.assertIn("first", body)        # bottom-up, so the first survives longest
        self.assertNotIn("third", body)

    def test_shedding_says_so_rather_than_going_quietly_shorter(self):
        body = plugin._fit_pushover_body(["E" * 900], ["x" * 300, "y" * 300], self.TAIL)
        self.assertIn("Two more details are in the file below.", body)
        self.assertNotIn("(", body.split("-- Ask Claude --")[0])

    def test_the_note_is_singular_for_one_line(self):
        body = plugin._fit_pushover_body(["E" * 900], ["x" * 300], self.TAIL)
        self.assertIn("One more detail is in the file below.", body)
        self.assertNotIn("details are", body)

    def test_the_money_and_the_prompt_always_survive(self):
        essential = ["PAID 4.00 kWh"]
        optional  = ["z" * 400 for _ in range(6)]
        body = plugin._fit_pushover_body(essential, optional, self.TAIL)
        self.assertIn("PAID 4.00 kWh", body)
        self.assertIn("-- Ask Claude --", body)
        self.assertTrue(body.endswith("read the file"))

    def test_a_last_resort_cut_is_marked_never_silent(self):
        """Essential + tail alone over the cap cannot be shed any further. It
        still must not be handed to Pushover to cut invisibly."""
        body = plugin._fit_pushover_body(["E" * 2000], [], self.TAIL)
        self.assertLessEqual(len(body), plugin.PUSHOVER_BODY_CAP)
        self.assertTrue(body.endswith("The rest is in the saved file."), body[-80:])
        self.assertNotIn("[", body)

    def test_no_optional_lines_at_all_is_fine(self):
        body = plugin._fit_pushover_body(["money"], [], self.TAIL)
        self.assertNotIn("in the file below", body)
        self.assertIn("money", body)


class TestVppExportRegisterCheck(unittest.TestCase):
    """_verify_vpp_export_registers — the one check both callers run.

    Extracted in v5.91.0 so _log_vpp_snapshot can act on the three registers it
    already reads every minute instead of only filing them to JSONL."""

    def _p(self, mode=0x06, submode="discharge", daytime=False,
           state=None, export_active=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.modbus      = MagicMock()
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        p.store = {
            "vpp_state":             plugin.VPP_ACTIVE if state is None else state,
            "export_active":         export_active,
            "vpp_export_mode":       mode,
            "vpp_export_submode":    submode,
            "vpp_bank_charge_cap_w": -1,
            "vpp_is_daytime":        daytime,
        }
        p.modbus.connected                         = True
        p.modbus.read_ems_mode.return_value        = mode
        p.modbus.read_charge_limit.return_value    = 0
        p.modbus.read_discharge_limit.return_value = 10000
        return p

    def test_supplied_values_cost_no_modbus_reads(self):
        """The entire point of the extraction. At the enforced 1000ms throttle
        every avoided read is a second of the poll budget back."""
        p = self._p()
        p._verify_vpp_export_registers(0x06, 0, 10000)
        p.modbus.read_ems_mode.assert_not_called()
        p.modbus.read_charge_limit.assert_not_called()
        p.modbus.read_discharge_limit.assert_not_called()

    def test_values_not_supplied_are_read(self):
        p = self._p()
        p._verify_vpp_export_registers()
        p.modbus.read_ems_mode.assert_called_once()
        p.modbus.read_discharge_limit.assert_called_once()

    def test_drift_is_caught_from_supplied_values_too(self):
        """A check that only worked on its own reads would leave the snapshot
        path decorative — which is exactly what it was before."""
        p = self._p(mode=0x06)
        p._verify_vpp_export_registers(0x02, 0, 10000)   # inverter drifted to 0x02
        p.modbus.set_remote_ems_mode.assert_called_once_with(0x06)

    def test_a_matching_mode_is_left_alone(self):
        p = self._p(mode=0x06)
        p._verify_vpp_export_registers(0x06, 0, 10000)
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_a_throttled_discharge_limit_is_reasserted(self):
        p = self._p()
        p._verify_vpp_export_registers(0x06, 0, 4000)
        p.modbus.set_discharge_limit.assert_called_once_with(10000)

    def test_it_refuses_outside_an_active_window(self):
        """The guard used to be the elif condition in _verify_ems_registers. Now
        that a second caller exists, a routine that RE-ASSERTS an export mode
        must be unable to fire outside a window whoever calls it."""
        p = self._p(state=plugin.VPP_IDLE)
        p._verify_vpp_export_registers(0x02, 10000, 10000)
        p.modbus.set_remote_ems_mode.assert_not_called()
        p.modbus.set_discharge_limit.assert_not_called()

    def test_it_refuses_when_the_export_is_not_active(self):
        p = self._p(export_active=False)
        p._verify_vpp_export_registers(0x02, 10000, 10000)
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_a_dead_socket_is_a_no_op(self):
        p = self._p()
        p.modbus.connected = False
        p._verify_vpp_export_registers(0x02, 10000, 4000)
        p.modbus.set_remote_ems_mode.assert_not_called()


class TestSnapshotActsOnWhatItReads(unittest.TestCase):
    """The WIRING, not the formatter. Before v5.91.0 the snapshot read the mode,
    the charge limit and the discharge limit every minute of every window and
    did nothing with them but write them to a file, so a drift arriving between
    manager cycles sat there recorded and uncorrected."""

    def _p(self, tmpdir):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.modbus      = MagicMock()
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        p.store = {
            "vpp_state":             plugin.VPP_ACTIVE,
            "export_active":         True,
            "vpp_export_mode":       0x06,
            "vpp_export_submode":    "discharge",
            "vpp_bank_charge_cap_w": -1,
            "vpp_is_daytime":        False,
            "vpp_last_snapshot_at":  0,
        }
        p.latest_inverter_data = {"batterySoc": 90.0, "pvPowerWatts": 0,
                                  "batteryPowerWatts": -5000, "homePowerWatts": 1000,
                                  "gridPowerWatts": -4000, "emsWorkMode": "Remote EMS",
                                  "gridStatus": "On-grid", "batteryTempC": 19.0,
                                  "batteryCellVoltage": 3.29,
                                  "plantRunningState": "Running"}
        p.modbus.connected                         = True
        p.modbus.read_ems_mode.return_value        = 0x02      # drifted
        p.modbus.read_charge_limit.return_value    = 0
        p.modbus.read_discharge_limit.return_value = 10000
        p._vpp_event_log_path = MagicMock(
            return_value=os.path.join(tmpdir, "snap.jsonl"))
        return p

    def _event(self):
        return {"start_time": datetime.now(timezone.utc) - timedelta(minutes=5)}

    def test_a_drift_seen_by_the_snapshot_is_acted_on(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._p(td)
            p._log_vpp_snapshot(self._event())
            p.modbus.set_remote_ems_mode.assert_called_once_with(0x06)

    def test_the_check_reuses_the_snapshot_reads_and_adds_none(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._p(td)
            p._log_vpp_snapshot(self._event())
            # Exactly one read of each: the snapshot's own. The check must not
            # go back to the bus for values it was handed.
            self.assertEqual(p.modbus.read_ems_mode.call_count, 1)
            self.assertEqual(p.modbus.read_charge_limit.call_count, 1)
            self.assertEqual(p.modbus.read_discharge_limit.call_count, 1)

    def test_a_failing_check_does_not_cost_us_the_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._p(td)
            p._verify_vpp_export_registers = MagicMock(side_effect=RuntimeError("boom"))
            p._log_vpp_snapshot(self._event())
            with open(os.path.join(td, "snap.jsonl"), encoding="utf-8") as fh:
                self.assertIn("snapshot", fh.read())

    def test_a_failing_snapshot_write_does_not_skip_the_check(self):
        """The two are independent on purpose — the register check is the half
        that can still save a paid window."""
        with tempfile.TemporaryDirectory() as td:
            p = self._p(td)
            p._vpp_event_log_path = MagicMock(side_effect=OSError("no path"))
            p._log_vpp_snapshot(self._event())
            p.modbus.set_remote_ems_mode.assert_called_once_with(0x06)


class TestVppSummaryHeadlinesThePaidHour(unittest.TestCase):
    """The message CliveS actually reads. It led with export_kwh — the counter
    delta across the whole driven run, tails included — while window_kwh, the
    only figure comparable with what Axle settles, was computed a few lines
    above, stored in the ledger, and shown nowhere.

    Tonight's window: 4.24 kWh over the run, 4.00 kWh inside the paid hour."""

    START = datetime(2026, 9, 5, 18, 30, tzinfo=timezone.utc)
    END   = datetime(2026, 9, 5, 19, 30, tzinfo=timezone.utc)

    def _write_log(self, path, export_kwh=4.24, n=61, grid_w=-4000):
        import json
        recs = []
        for i in range(n):
            recs.append({"type": "snapshot",
                         "logged_at": (self.START + timedelta(seconds=60 * i)).isoformat(),
                         "event_elapsed_secs": 60.0 * i,
                         "soc_pct": 97.0 - i * 0.25, "pv_w": 0,
                         "battery_w": -5150, "home_w": 1150, "grid_w": grid_w,
                         "ems_work_mode": "Remote EMS", "ems_mode_register": 6,
                         "ems_mode_name": "Discharge ESS First", "driver": "self",
                         "charge_limit_w": 10000, "discharge_limit_w": 10000,
                         "grid_status": "On-grid", "battery_temp_c": 19.5,
                         "battery_cell_v": 3.29, "plant_state": "Running"})
        recs.append({"type": "event_ended",
                     "logged_at": self.END.isoformat(), "export_kwh": export_kwh})
        with open(path, "w", encoding="utf-8") as fh:
            for r in recs:
                fh.write(json.dumps(r) + "\n")

    def _run(self, tmpdir, export_kwh=4.24, n=61):
        # The real file path is about 160 characters and is part of the body, so
        # a short temp path understates the body by about 90 (10-Nov-2026).
        folder = os.path.join(tmpdir, "p" * max(1, 150 - len(tmpdir)))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "ev.jsonl")
        self._write_log(path, export_kwh=export_kwh, n=n)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {"axleVppRatePerKwh": "1.00", "inverterMaxKw": "10.0"}
        p.store       = {"vpp_is_daytime": False}
        p._vpp_event_log_path      = MagicMock(return_value=path)
        p._record_vpp_ledger_event = MagicMock()
        p._send_pushover           = MagicMock()
        p._update_vpp_device       = MagicMock()
        p._summarise_vpp_event({"start_time": self.START, "end_time": self.END,
                                "duration_hrs": 1.0})
        p._send_pushover.assert_called_once()
        title, body = p._send_pushover.call_args.args[0], p._send_pushover.call_args.args[1]
        return p, title, body

    def test_the_title_leads_with_the_paid_hour(self):
        with tempfile.TemporaryDirectory() as td:
            _, title, _ = self._run(td)
            self.assertEqual(title, "VPP window done - 4 kWh sold")
            self.assertNotIn("4.24", title)

    def test_the_body_opens_with_the_paid_hour_and_its_worth(self):
        with tempfile.TemporaryDirectory() as td:
            _, _, body = self._run(td)
            first = body.splitlines()[0]
            self.assertIn("We sold 4 kWh inside the paid hour", first)
            self.assertIn("\u00a34.00 at 100p a unit", first)
            self.assertNotIn("GBP", body)

    def test_the_run_total_is_still_there_and_explained(self):
        """Not hidden — a reader who knows the tails exist must still be able to
        see them, and be told why they are worth less."""
        with tempfile.TemporaryDirectory() as td:
            _, _, body = self._run(td)
            self.assertIn("4.24 kWh", body)
            self.assertIn("0.24 kWh", body)
            self.assertIn("ordinary export rate", body)

    def test_a_number_never_appears_without_what_it_means(self):
        """The standing notification rule. Every figure in the prose half has to
        arrive beside the thing that makes it good or bad news."""
        with tempfile.TemporaryDirectory() as td:
            _, _, body = self._run(td)
            prose = body.split("-- Ask Claude --")[0]
            for token in ("paid hour", "worth about", "either side of the window"):
                self.assertIn(token, prose)

    def test_the_body_is_pure_ascii(self):
        """Pushover, and the estate's standing no-Unicode rule. The title carried
        an em-dash and the separator was box-drawing until v5.91.0."""
        with tempfile.TemporaryDirectory() as td:
            _, title, body = self._run(td)
            for s, name in ((title, "title"), (body, "body")):
                bad = [c for c in s if ord(c) > 127 and c != "\u00a3"]
                self.assertEqual(bad, [], f"non-ASCII in {name}: {bad!r}")

    def test_the_body_fits_pushovers_cap(self):
        """1062 characters on the first draft of the plain-English rewrite, and
        Pushover would have cut the last line of the prompt without a word."""
        with tempfile.TemporaryDirectory() as td:
            _, _, body = self._run(td)
            self.assertLessEqual(len(body), plugin.PUSHOVER_BODY_CAP)

    def test_the_prose_half_is_sentences_not_a_value_dump(self):
        with tempfile.TemporaryDirectory() as td:
            _, _, body = self._run(td)
            prose = body.split("-- Ask Claude --")[0]
            self.assertNotIn("|", prose)
            self.assertNotIn("=", prose)
            for line in [l for l in prose.splitlines() if l.strip()]:
                self.assertTrue(line.rstrip().endswith("."),
                                f"not a sentence: {line!r}")

    def test_the_ask_claude_prompt_survives_intact(self):
        with tempfile.TemporaryDirectory() as td:
            _, _, body = self._run(td)
            self.assertIn("-- Ask Claude --", body)
            self.assertIn("_verify_ems_registers", body)

    def test_the_ledger_is_given_both_figures(self):
        with tempfile.TemporaryDirectory() as td:
            p, _, _ = self._run(td)
            kwargs = p._record_vpp_ledger_event.call_args.kwargs
            self.assertAlmostEqual(kwargs["window_kwh"], 4.0, places=2)
            self.assertAlmostEqual(
                p._record_vpp_ledger_event.call_args.args[1], 4.24, places=2)

    def test_no_snapshots_means_the_run_total_is_not_passed_off_as_settled(self):
        """A window whose snapshots we lost must say so rather than quoting the
        run total as though Axle would pay it."""
        with tempfile.TemporaryDirectory() as td:
            _, title, body = self._run(td, n=0)
            self.assertIn("4.24", title)
            self.assertIn("could not be measured", body)
            self.assertIn("not as what Axle will settle", body)

    NAME = "2026-09-05_1830.jsonl"

    def _path_of_length(self, td, length):
        """A log path of exactly `length` characters, whatever the temp dir.

        The real event-log path is 157 characters and is part of the body. A
        temp dir is about 50 on a Mac and 12 on CI, and that difference is the
        whole margin: the first plain-English draft came out at 1062 characters
        IN PRODUCTION while a short-path fixture sat comfortably inside the cap,
        and on 10-Nov-2026 a fixture built on the temp dir's own length shed a
        different number of lines on CI than on the Mac. A fixture only ever
        tests the regime it was built in, so the length is fixed here."""
        pad = length - len(td) - len(self.NAME) - 2
        self.assertGreater(pad, 0, "temp dir too long for this fixture")
        deep = os.path.join(td, "p" * pad)
        os.makedirs(deep, exist_ok=True)
        path = os.path.join(deep, self.NAME)
        self.assertEqual(len(path), length)
        return path

    def _body_for_path_length(self, length):
        with tempfile.TemporaryDirectory() as td:
            path = self._path_of_length(td, length)
            self._write_log(path)
            p = plugin.Plugin.__new__(plugin.Plugin)
            p.logger, p.pluginPrefs = MagicMock(), {"axleVppRatePerKwh": "1.00"}
            p.store = {"vpp_is_daytime": False}
            p._vpp_event_log_path      = MagicMock(return_value=path)
            p._record_vpp_ledger_event = MagicMock()
            p._send_pushover           = MagicMock()
            p._update_vpp_device       = MagicMock()
            p._summarise_vpp_event({"start_time": self.START, "end_time": self.END,
                                    "duration_hrs": 1.0})
            return p._send_pushover.call_args.args[1]

    def test_a_real_length_path_still_fits_the_cap(self):
        body = self._body_for_path_length(157)
        self.assertGreater(len(body), 900, "fixture no longer near the cap")
        self.assertLessEqual(len(body), plugin.PUSHOVER_BODY_CAP)
        self.assertIn("inside the paid hour", body)
        self.assertIn("_verify_ems_registers", body)

    def test_a_longer_path_sheds_a_detail_and_says_so(self):
        body = self._body_for_path_length(200)
        self.assertLessEqual(len(body), plugin.PUSHOVER_BODY_CAP)
        # It only fits because a diagnostic line was shed, and it says so.
        self.assertRegex(body, r"more details? (is|are) in the file below\.")
        # And what was shed is never the money or the prompt.
        self.assertIn("inside the paid hour", body)
        self.assertIn("_verify_ems_registers", body)

    def test_a_trivial_tail_is_not_worth_a_sentence(self):
        """Below a tenth of a unit the tails are rounding. Saying it every time
        trains the reader to skip the line that matters when a window genuinely
        over-runs."""
        with tempfile.TemporaryDirectory() as td:
            _, _, body = self._run(td, export_kwh=4.02)
            self.assertNotIn("either side of the window", body)


class TestLedgerFreshness(unittest.TestCase):
    """The Axle earnings ledger had NO staleness guard at all.

    _record_vpp_api_status exists because a dead events endpoint "looks exactly
    like a quiet week" — this install polled a revoked token for six weeks in
    silence. The ledger, which is the other Axle feed, had nothing: axle_age_days
    was computed on every summary and rendered by nothing, and the only warning
    sat inside a menu item the user had to fire by hand. On 05-Sep-2026 the Axle
    side was 17.2 days old and not one thing on this system had said so."""

    def _p(self, age_days=None, axle_on=True, limit="7", load_error=None):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {"axleEnabled": axle_on, "ledgerStaleDays": limit}
        p.store       = {"vpp_ledger_stale": "", "vpp_ledger_logged": 0.0}
        summary = {"axle_age_days": age_days}
        if load_error:
            summary["load_error"] = load_error
        p._vpp_ledger_summary = MagicMock(return_value=summary)
        return p

    def test_a_fresh_ledger_is_silent(self):
        p = self._p(age_days=2.0)
        p._check_ledger_freshness()
        self.assertEqual(p.store["vpp_ledger_stale"], "")

    def test_a_stale_ledger_says_how_old(self):
        p = self._p(age_days=17.2)
        p._check_ledger_freshness()
        self.assertIn("17 days ago", p.store["vpp_ledger_stale"])

    def test_one_day_is_singular(self):
        p = self._p(age_days=1.0, limit="1")
        p._check_ledger_freshness()
        self.assertIn("1 day ago", p.store["vpp_ledger_stale"])
        self.assertNotIn("1 days", p.store["vpp_ledger_stale"])

    def test_never_imported_is_not_reported_as_fresh(self):
        """The absent-state fault this estate keeps meeting. An empty ledger has
        an age of None; treating that as fresh would make a feed that has NEVER
        delivered read healthier than one a day late."""
        p = self._p(age_days=None)
        p._check_ledger_freshness()
        self.assertIn("ever been imported", p.store["vpp_ledger_stale"])

    def test_an_unreadable_ledger_is_reported_distinctly(self):
        p = self._p(age_days=None, load_error="ValueError: bad json")
        p._check_ledger_freshness()
        self.assertIn("could not be read", p.store["vpp_ledger_stale"])

    def test_a_non_axle_install_is_never_warned(self):
        """Someone who never joined Axle must not be told to feed a ledger they
        will never have."""
        p = self._p(age_days=999.0, axle_on=False)
        p._check_ledger_freshness()
        self.assertEqual(p.store["vpp_ledger_stale"], "")

    def test_zero_threshold_turns_the_check_off(self):
        p = self._p(age_days=999.0, limit="0")
        p._check_ledger_freshness()
        self.assertEqual(p.store["vpp_ledger_stale"], "")

    def test_a_junk_threshold_falls_back_rather_than_raising(self):
        """The house rule: coerce a pref AND guard the coercion. A textfield can
        hold anything, and a dialog save turns even a number into a string."""
        p = self._p(age_days=17.2, limit="not a number")
        p._check_ledger_freshness()
        self.assertIn("17 days ago", p.store["vpp_ledger_stale"])

    def test_a_string_threshold_is_compared_numerically(self):
        """A saved textfield arrives as a STRING — comparing it to a float
        directly is the TypeError this plugin has hit before."""
        p = self._p(age_days=9.0, limit="7")
        p._check_ledger_freshness()
        self.assertNotEqual(p.store["vpp_ledger_stale"], "")


class TestLedgerStatusLogging(unittest.TestCase):
    """Log once, then hourly, and say so when it recovers — the exact contract
    _record_vpp_api_status already keeps for the events feed."""

    def _p(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.store  = {"vpp_ledger_stale": "", "vpp_ledger_logged": 0.0}
        return p

    def test_first_occurrence_logs(self):
        p = self._p()
        with patch.object(plugin, "log") as lg:
            p._record_vpp_ledger_status("stale")
            lg.assert_called_once()
            self.assertEqual(lg.call_args.args[1], "WARNING")

    def test_the_same_problem_does_not_re_log_within_the_hour(self):
        p = self._p()
        with patch.object(plugin, "log") as lg:
            p._record_vpp_ledger_status("stale")
            p._record_vpp_ledger_status("stale")
            p._record_vpp_ledger_status("stale")
            self.assertEqual(lg.call_count, 1)

    def test_it_never_nags(self):
        """Once, on change - and never again while the condition stands.

        It used to repeat hourly, copied from the events-feed guard. That guard
        watches something that can recover on its own; this one cannot, because
        only a person can feed the ledger. So the repeat was a nag rather than
        news: it fired five times in one hour on 05-Sep-2026 and would have gone
        on for ever. The live state lives on the device as ledgerStatus."""
        p = self._p()
        with patch.object(plugin, "log") as lg:
            p._record_vpp_ledger_status("stale")
            for _ in range(50):
                p.store["vpp_ledger_logged"] -= 3601     # however much time passes
                p._record_vpp_ledger_status("stale")
            self.assertEqual(lg.call_count, 1)

    def test_a_changed_problem_logs_immediately(self):
        p = self._p()
        with patch.object(plugin, "log") as lg:
            p._record_vpp_ledger_status("stale by 8 days")
            p._record_vpp_ledger_status("stale by 9 days")
            self.assertEqual(lg.call_count, 2)

    def test_recovery_is_announced(self):
        """Silence on recovery leaves the last word on the subject being an
        error, which reads as still broken."""
        p = self._p()
        p._record_vpp_ledger_status("stale")
        with patch.object(plugin, "log") as lg:
            p._record_vpp_ledger_status("")
            lg.assert_called_once()
            self.assertIn("being fed again", lg.call_args.args[0])

    def test_recovery_from_healthy_is_not_announced(self):
        p = self._p()
        with patch.object(plugin, "log") as lg:
            p._record_vpp_ledger_status("")
            lg.assert_not_called()

    def test_a_changed_verdict_refreshes_the_device_immediately(self):
        """_update_vpp_device runs at tick stage 6 and this check at 12b, so on
        the tick that first finds the ledger stale the device has already been
        written with the old verdict — and the next VPP poll is up to ten minutes
        away. Live-caught: the log said "not being fed" while the control page
        said "being fed" at the same moment."""
        p = self._p()
        p._update_vpp_device = MagicMock()
        p._record_vpp_ledger_status("stale")
        p._update_vpp_device.assert_called_once()

    def test_an_unchanged_verdict_does_not_touch_the_device(self):
        p = self._p()
        p._record_vpp_ledger_status("stale")
        p._update_vpp_device = MagicMock()
        p._record_vpp_ledger_status("stale")
        p._update_vpp_device.assert_not_called()

    def test_a_failing_device_write_cannot_break_status_recording(self):
        p = self._p()
        p._update_vpp_device = MagicMock(side_effect=RuntimeError("boom"))
        p._record_vpp_ledger_status("stale")
        self.assertEqual(p.store["vpp_ledger_stale"], "stale")

    def test_the_message_is_plain_english_not_a_value_dump(self):
        p = self._p()
        with patch.object(plugin, "log") as lg:
            p._record_vpp_ledger_status("the last import was 17 days ago")
            msg = lg.call_args.args[0]
        self.assertNotIn("|", msg)
        self.assertNotIn("=", msg)
        self.assertEqual([c for c in msg if ord(c) > 127], [])


class TestMergeAxlePayloadSeam(unittest.TestCase):
    """The single merge path any automated feed will land on."""

    def _p(self, tmpdir, ledger=None):
        import json as _j
        path = os.path.join(tmpdir, "vpp_ledger.json")
        with open(path, "w", encoding="utf-8") as fh:
            _j.dump(ledger if ledger is not None else {"schema": 1, "axle": {}, "local": []}, fh)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {"axleEnabled": True, "ledgerStaleDays": "7"}
        p.store       = {"vpp_ledger_stale": "", "vpp_ledger_logged": 0.0}
        p._vpp_ledger_path = MagicMock(return_value=path)
        p._vpp_ledger_cache = ("stale-mtime", {"cached": True})
        return p, path

    PAYLOAD = {"transactions": [{
        "transaction_id": "tx-1", "transaction_type": "flex event",
        "start_time": "2026-09-05T18:30:00+00:00",
        "end_time": "2026-09-05T19:30:00+00:00",
        "flex_kwh": -3.9, "credit_pence": 390}]}

    def test_a_payload_is_merged_and_counted(self):
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            self.assertEqual(p._merge_axle_payload(self.PAYLOAD), 1)

    def test_the_summary_cache_is_invalidated(self):
        """Three dashboard pages read that cache, and it is keyed on file mtime
        — a merge that left it set would serve the pre-merge figures."""
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            stale = p._vpp_ledger_cache
            p._merge_axle_payload(self.PAYLOAD)
            self.assertIsNot(p._vpp_ledger_cache, stale)
            # And a read now reflects the merge rather than the pre-merge cache.
            self.assertEqual(p._vpp_ledger_summary()["events_total"], 1)

    def test_re_merging_the_same_payload_adds_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            p._merge_axle_payload(self.PAYLOAD)
            self.assertEqual(p._merge_axle_payload(self.PAYLOAD), 0)

    def test_it_refuses_a_ledger_that_did_not_parse(self):
        """save_ledger drops the load_error marker and rewrites the file whole,
        so merging over an unparseable ledger destroys both the evidence and
        whatever was still in it."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "vpp_ledger.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{ this is not json")
            p = plugin.Plugin.__new__(plugin.Plugin)
            p.logger = MagicMock()
            p.pluginPrefs = {"axleEnabled": True}
            p.store = {}
            p._vpp_ledger_path = MagicMock(return_value=path)
            p._vpp_ledger_cache = None
            with self.assertRaises(RuntimeError):
                p._merge_axle_payload(self.PAYLOAD)
            # And the damaged file is left exactly as found, for inspection.
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "{ this is not json")

    def test_the_cache_is_dropped_even_when_the_mtime_does_not_move(self):
        """The explicit invalidation is not redundant with the mtime key.

        _vpp_ledger_summary caches on `cached[0] == mtime`, so on any filesystem
        whose mtime is coarse (a network share, or anything with one-second
        granularity) a merge landing inside the same tick as the previous read
        would serve the PRE-merge figures to the three dashboard pages that poll
        it. APFS timestamps are fine-grained enough that a natural test can never
        reach this, which is exactly why it needs pinning rather than assuming —
        a mutation removing the invalidation survived the first sweep.
        """
        with tempfile.TemporaryDirectory() as td:
            p, path = self._p(td)
            with patch("os.path.getmtime", return_value=1234.0):
                before = p._vpp_ledger_summary()          # populates at the frozen mtime
                self.assertEqual(before["events_total"], 0)
                p._merge_axle_payload(self.PAYLOAD)
                after = p._vpp_ledger_summary()
            self.assertEqual(after["events_total"], 1,
                             "served a pre-merge summary because the mtime had not moved")

    def test_payments_without_an_id_are_reported_not_dropped_quietly(self):
        """06-Nov-2026: an import without the ids reported success and left
        four email stand-ins in place."""
        bare = {k: v for k, v in self.PAYLOAD["transactions"][0].items()
                if k != "transaction_id"}
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            with patch.object(plugin, "vpp_log") as vlog:
                self.assertEqual(p._merge_axle_payload({"transactions": [bare, bare]}), 0)
            warned = [c for c in vlog.call_args_list
                      if len(c.args) > 1 and c.args[1] == "WARNING"
                      and "no transaction ID" in c.args[0]]
            self.assertEqual(len(warned), 1)
            self.assertIn("2 payments", warned[0].args[0])
            self.assertIn("they were left out", warned[0].args[0])

    def test_a_payload_with_ids_raises_no_such_warning(self):
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            with patch.object(plugin, "vpp_log") as vlog:
                p._merge_axle_payload(self.PAYLOAD)
            self.assertFalse([c for c in vlog.call_args_list
                              if "no transaction ID" in str(c)])

    def test_a_successful_merge_clears_a_standing_staleness_warning(self):
        """Waiting up to six hours for the next tick would leave the log
        contradicting the screen."""
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            p.store["vpp_ledger_stale"] = "the last import was 17 days ago"
            p._merge_axle_payload(self.PAYLOAD)
            self.assertEqual(p.store["vpp_ledger_stale"], "")


class TestSettlementEmailWiring(unittest.TestCase):
    """The WIRING, not the parser. test_axle_email covers the parse; this covers
    the plugin path a real trigger walks — which is where a feature that parses
    perfectly can still file nothing."""

    SENDER  = "Axle Energy <noreply@axle.energy>"
    SUBJECT = "Recent grid event - results are in!"
    BODY    = ("Hey, We've crunched the numbers - you exported 3.87 kWh during the grid "
               "event on Sun 16th August. Earned GBP 3.87. 3.87 kWh @ GBP 1.00/kWh")
    AT      = datetime(2026, 8, 19, 16, 32, tzinfo=timezone.utc)

    def _p(self, tmpdir, local_rows=None):
        import json as _j
        path = os.path.join(tmpdir, "vpp_ledger.json")
        rows = local_rows if local_rows is not None else [{
            "start_time": "2026-08-16T19:00:00+00:00",
            "end_time":   "2026-08-16T20:00:00+00:00",
            "export_kwh": 4.32, "window_kwh": 3.997, "rate_per_kwh": 1.0,
            "estimate_gbp": 4.0, "driver": "self"}]
        with open(path, "w", encoding="utf-8") as fh:
            _j.dump({"schema": 1, "axle": {}, "local": rows}, fh)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {"axleEnabled": True, "ledgerStaleDays": "7"}
        p.store       = {"vpp_ledger_stale": "", "vpp_ledger_logged": 0.0}
        p._vpp_ledger_path  = MagicMock(return_value=path)
        p._vpp_ledger_cache = None
        p._update_vpp_device = MagicMock()
        return p, path

    def test_the_window_comes_from_our_own_ledger_row(self):
        """The email never states the clock times in text — they are inside the
        chart image. We drove the window, so we hold it."""
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            self.assertEqual(p._window_for_event_date(date(2026, 8, 16)),
                             ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00"))

    def test_the_window_is_matched_on_the_local_date_the_email_names(self):
        """Rows are stored UTC; the email says "Sun 16th August", which is local.
        A 23:30 BST event is the 16th locally and the 16th at 22:30 UTC, but the
        principle is the date the reader sees."""
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            self.assertIsNone(p._window_for_event_date(date(2026, 8, 15)))

    def test_the_window_falls_back_to_axles_own_event_list(self):
        """Events from before self-drive shipped - and any the plugin did not
        drive at all, because it was down - have no local row. Axle's own event
        list carries the window for those, and without it a settlement for an
        event we missed could never be filed: the money would arrive with
        nothing recording it. Proven against five real pre-June settlements."""
        import json as _j
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "vpp_ledger.json")
            with open(path, "w", encoding="utf-8") as fh:
                _j.dump({"schema": 1, "local": [], "axle": {"events": [
                    {"event_id": "x", "start_time": "2026-08-16T19:00:00+00:00",
                     "end_time": "2026-08-16T20:00:00+00:00"}]}}, fh)
            p = plugin.Plugin.__new__(plugin.Plugin)
            p.logger = MagicMock()
            p._vpp_ledger_path = MagicMock(return_value=path)
            self.assertEqual(p._window_for_event_date(date(2026, 8, 16)),
                             ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00"))

    def test_an_email_is_parsed_and_filed(self):
        with tempfile.TemporaryDirectory() as td:
            p, path = self._p(td)
            note = p._ingest_settlement_email(self.SENDER, self.SUBJECT, self.BODY, self.AT)
            self.assertEqual(note, "")
            import json as _j
            with open(path, encoding="utf-8") as fh:
                tx = _j.load(fh)["axle"]["transactions"]
            self.assertEqual(len(tx), 1)
            self.assertEqual(tx[0]["credit_pence"], 387)
            self.assertEqual(tx[0]["transaction_id"], "email-2026-08-16T19:00")

    def test_re_filing_the_same_email_is_harmless(self):
        """Axle can resend, and a trigger can double-fire. The merge is keyed on
        the window, so the second import must not double-count the event."""
        with tempfile.TemporaryDirectory() as td:
            p, path = self._p(td)
            p._ingest_settlement_email(self.SENDER, self.SUBJECT, self.BODY, self.AT)
            p._ingest_settlement_email(self.SENDER, self.SUBJECT, self.BODY, self.AT)
            import json as _j
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(len(_j.load(fh)["axle"]["transactions"]), 1)

    def test_filing_an_email_clears_the_staleness_warning(self):
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            p.store["vpp_ledger_stale"] = "the last import was 17 days ago"
            p._ingest_settlement_email(self.SENDER, self.SUBJECT, self.BODY, self.AT)
            self.assertEqual(p.store["vpp_ledger_stale"], "")

    def test_an_unusable_axle_email_warns_rather_than_vanishing(self):
        """A settlement that quietly fails to land is the exact failure the
        staleness guard exists to end."""
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td, local_rows=[])       # we drove no window that day
            with patch.object(plugin, "log") as lg:
                note = p._ingest_settlement_email(self.SENDER, self.SUBJECT, self.BODY, self.AT)
            self.assertIn("no record of driving a window", note)
            self.assertTrue(any(c.args[1] == "WARNING" for c in lg.call_args_list if len(c.args) > 1))

    def test_an_unrelated_message_is_ignored_quietly(self):
        """The Email+ trigger matches on a string, so other mail will reach this.
        An unrelated message is not a fault and must not log as one."""
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._p(td)
            with patch.object(plugin, "log") as lg:
                p._ingest_settlement_email("someone@example.com", "Lunch?", "hello", self.AT)
            lg.assert_not_called()

    def test_a_disabled_email_device_is_refused_not_read(self):
        """A disabled device's states are FROZEN at whatever they held when it
        was switched off, and every read still succeeds — so reading one would
        re-file a months-old message as though it had just arrived."""
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p._ingest_settlement_email = MagicMock()
        email_dev = MagicMock()
        email_dev.enabled = False
        email_dev.name = "Email+ IMAP Server"
        action = MagicMock()
        action.props = {"emailDeviceId": "1568150849"}
        with patch.object(plugin, "indigo") as ind, patch.object(plugin, "log") as lg:
            ind.devices = {1568150849: email_dev}
            p.actionIngestAxleSettlementEmail(action)
        p._ingest_settlement_email.assert_not_called()
        self.assertTrue(any(c.args[1] == "ERROR" for c in lg.call_args_list if len(c.args) > 1))

    def test_no_device_chosen_is_an_error_not_a_crash(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p._ingest_settlement_email = MagicMock()
        action = MagicMock()
        action.props = {}
        with patch.object(plugin, "indigo") as ind, patch.object(plugin, "log") as lg:
            ind.devices = {}
            p.actionIngestAxleSettlementEmail(action)
        p._ingest_settlement_email.assert_not_called()
        lg.assert_called_once()


class TestAxleMailScan(unittest.TestCase):
    """Reading the settlement mail out of Apple Mail's own files.

    No mailbox login, no credential, no forwarding rule — Mail has already
    downloaded the messages under the user's account and the plugin host can
    read them. Verified on a live host 05-Sep-2026."""

    RAW = (b"123\n"
           b"From: Axle Energy <noreply@axle.energy>\n"
           b"Subject: Recent grid event - results are in!\n"
           b"Date: Wed, 19 Aug 2026 16:32:00 +0000\n"
           b"Content-Type: text/plain; charset=utf-8\n\n"
           b"you exported 3.87 kWh during the grid event on Sun 16th August. "
           b"You earned GBP 3.87. 3.87 kWh @ GBP 1.00/kWh\n")

    def _store(self, td, raw=None, name="msg.emlx"):
        d = os.path.join(td, "V10", "INBOX.mbox", "Data", "0", "Messages")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), "wb") as fh:
            fh.write(raw if raw is not None else self.RAW)
        return os.path.join(td, "V*")

    def test_it_finds_and_reads_a_settlement_message(self):
        with tempfile.TemporaryDirectory() as td:
            g = self._store(td)
            msgs = list(plugin._axle_email.iter_settlement_messages(root_glob=g))
            self.assertEqual(len(msgs), 1)
            sender, subject, body, received = msgs[0]
            self.assertIn("noreply@axle.energy", sender)
            self.assertIn("results are in", subject)
            self.assertIn("3.87 kWh", body)
            self.assertEqual(received.year, 2026)

    def test_unrelated_mail_is_never_opened(self):
        """The prefilter is on the raw bytes, so someone else's mail is skipped
        without ever being parsed."""
        with tempfile.TemporaryDirectory() as td:
            g = self._store(td, raw=b"9\nFrom: mum@example.com\nSubject: Lunch?\n\nhello\n")
            self.assertEqual(list(plugin._axle_email.iter_settlement_messages(root_glob=g)), [])

    def test_other_axle_mail_is_skipped(self):
        """Axle send four other kinds of message; only the settlement one counts."""
        with tempfile.TemporaryDirectory() as td:
            raw = self.RAW.replace(b"Recent grid event - results are in!", b"Upcoming Grid Event")
            g = self._store(td, raw=raw)
            self.assertEqual(list(plugin._axle_email.iter_settlement_messages(root_glob=g)), [])

    def test_a_message_older_than_the_window_is_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            g = self._store(td)
            future = time.time() + 999 * 86400        # push the cutoff past the file
            self.assertEqual(
                list(plugin._axle_email.iter_settlement_messages(root_glob=g, now=future)), [])

    def test_a_corrupt_message_does_not_stop_the_scan(self):
        """One unreadable file must not cost the others. A scan that dies on the
        first bad message would silently import nothing.

        The broken fixture must carry the Axle markers, or the byte prefilter
        rejects it long before the parser is reached and the test proves nothing
        - which is exactly what an earlier version of it did, and a mutation
        making the parse fatal survived because of it. Markers present, no
        newline, so the .emlx split raises."""
        with tempfile.TemporaryDirectory() as td:
            g = self._store(td)
            self._store(td, raw=b"noreply@axle.energy results are in \xff\xfe", name="broken.emlx")
            self.assertEqual(len(list(plugin._axle_email.iter_settlement_messages(root_glob=g))), 1)

    def test_a_missing_mail_store_is_not_an_exception(self):
        self.assertEqual(
            list(plugin._axle_email.iter_settlement_messages(root_glob="/nonexistent/V*")), [])

    def test_the_mail_root_glob_is_not_pinned_to_a_version(self):
        """~/Library/Mail/V10 becomes V11 at some macOS release. A pinned path
        would stop finding anything, silently."""
        self.assertIn("V*", plugin._axle_email.MAIL_ROOT_GLOB)


class TestAxleMailScanIsOptIn(unittest.TestCase):
    """Reading someone's personal mail store is not a thing to start doing
    because they upgraded. This plugin is published."""

    def _p(self, scan=True, axle=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {"axleScanMail": scan, "axleEnabled": axle}
        p.store       = {"mail_scan_problem": "", "mail_scan_logged": 0.0}
        p._ingest_settlement_email = MagicMock(return_value="")
        return p

    def test_it_does_nothing_when_the_pref_is_off(self):
        p = self._p(scan=False)
        with patch.object(plugin._axle_email, "iter_settlement_messages") as it:
            p._scan_axle_mail()
        it.assert_not_called()

    def test_it_does_nothing_when_axle_itself_is_off(self):
        p = self._p(axle=False)
        with patch.object(plugin._axle_email, "iter_settlement_messages") as it:
            p._scan_axle_mail()
        it.assert_not_called()

    def test_the_default_is_off(self):
        """Read from PluginConfig.xml, not from a constant in the test — the
        default that matters is the one a new user actually gets."""
        import xml.etree.ElementTree as ET
        here = os.path.dirname(os.path.abspath(plugin.__file__))
        root = ET.parse(os.path.join(here, "PluginConfig.xml")).getroot()
        fields = [f for f in root.iter("Field") if f.get("id") == "axleScanMail"]
        self.assertEqual(len(fields), 1)
        self.assertEqual((fields[0].get("defaultValue") or "").lower(), "false")

    def test_finding_no_messages_is_reported_not_swallowed(self):
        """A scan that silently returns nothing looks exactly like a quiet month
        of no events - the trap both other Axle feeds have been caught by."""
        p = self._p()
        with patch.object(plugin._axle_email, "iter_settlement_messages", return_value=iter([])), \
             patch.object(plugin._axle_email, "mail_roots", return_value=["/somewhere"]), \
             patch.object(plugin, "log") as lg:
            p._scan_axle_mail()
        self.assertIn("no Axle settlement emails found", p.store["mail_scan_problem"])
        self.assertTrue(any(c.args[1] == "WARNING" for c in lg.call_args_list if len(c.args) > 1))

    def test_a_missing_mail_store_is_reported_distinctly(self):
        p = self._p()
        with patch.object(plugin._axle_email, "mail_roots", return_value=[]), \
             patch.object(plugin, "log") as lg:
            p._scan_axle_mail()
        self.assertIn("no Apple Mail store", p.store["mail_scan_problem"])
        lg.assert_called_once()

    def test_recovery_is_announced(self):
        p = self._p()
        p.store["mail_scan_problem"] = "no Axle settlement emails found"
        with patch.object(plugin._axle_email, "mail_roots", return_value=["/x"]), \
             patch.object(plugin._axle_email, "iter_settlement_messages",
                          return_value=iter([("a", "b", "c", None)])), \
             patch.object(plugin, "log") as lg:
            p._scan_axle_mail()
        self.assertEqual(p.store["mail_scan_problem"], "")
        self.assertTrue(any("finding settlement emails again" in c.args[0] for c in lg.call_args_list))


class TestVppLogRouting(unittest.TestCase):
    """VPP narration belongs in the plugin's own log, faults in the event log.

    CliveS asked for the VPP lines out of the Indigo event log on 06-Sep-2026 —
    there is a lot of it and there will be more, once per event, for ever. The
    danger in obliging is over-shooting: a fault that stops reaching the event
    log is invisible to Log_Error_Watch.py, which is the estate's only watcher."""

    def test_routine_narration_does_not_reach_the_event_log(self):
        with patch.object(plugin, "indigo") as ind, \
             patch.object(plugin, "_write_plugin_log") as wpl:
            plugin.vpp_log("[VPP] mode 0x06, battery tops the export up")
        ind.server.log.assert_not_called()
        wpl.assert_called_once()

    def test_a_warning_still_reaches_the_event_log(self):
        """Log_Error_Watch reads the EVENT log and nothing else. A VPP fault that
        only lands in the plugin's own file is a fault nobody is watching."""
        with patch.object(plugin, "indigo") as ind, patch.object(plugin, "_write_plugin_log"):
            plugin.vpp_log("[VPP] something broke", "WARNING")
        ind.server.log.assert_called_once()

    def test_an_error_still_reaches_the_event_log(self):
        with patch.object(plugin, "indigo") as ind, patch.object(plugin, "_write_plugin_log"):
            plugin.vpp_log("[VPP] something broke badly", "ERROR")
        ind.server.log.assert_called_once()

    def test_the_event_log_line_keeps_its_real_level(self):
        """A string level is silently ignored by indigo.server.log and the line
        logs as plain Info — the estate-wide bug of 21-Jul-2026. The level must
        survive the extra hop through vpp_log."""
        import logging as _l
        with patch.object(plugin, "indigo") as ind, patch.object(plugin, "_write_plugin_log"):
            plugin.vpp_log("[VPP] broke", "ERROR")
        self.assertEqual(ind.server.log.call_args.kwargs.get("level"), _l.ERROR)

    def test_narration_is_still_kept_not_thrown_away(self):
        """Quieter, not lost. The whole narrative still lands in the plugin's own
        daily file, which is where you go when you want it."""
        with patch.object(plugin, "indigo"), patch.object(plugin, "_write_plugin_log") as wpl:
            plugin.vpp_log("[VPP] Pre-charge complete")
        self.assertIn("Pre-charge complete", wpl.call_args.args[1])

    def test_a_recovery_can_be_forced_to_the_event_log(self):
        """A recovery's warning half went to the event log, so the all-clear must
        too - otherwise the event log's last word on the subject stays an error,
        which reads as still broken."""
        with patch.object(plugin, "indigo") as ind, patch.object(plugin, "_write_plugin_log"):
            plugin.vpp_log("[VPP] fed again", event=True)
        ind.server.log.assert_called_once()

    def test_every_vpp_call_site_goes_through_the_wrapper(self):
        """Structural: one new `log(f"[VPP] ...")` slipped in later would put that
        line straight back in the event log, and nobody would notice until the
        log filled up again. 93 call sites were routed; none may drift back."""
        import re
        import _plugin_source
        src = _plugin_source.plugin_source()
        stray = re.findall(r'(?<![\w.])log\(\s*f?"\[VPP\]', src)
        self.assertEqual(stray, [], f"{len(stray)} [VPP] call(s) bypassing vpp_log()")
        # ...and the scan actually found the call sites, rather than passing
        # vacuously on a regex that matches nothing.
        self.assertGreater(len(re.findall(r'vpp_log\(\s*f?"\[VPP\]', src)), 80)


class TestSettlementDivergence(unittest.TestCase):
    """Did what we drove land inside the paid hour?

    THE FIRST VERSION OF THIS CHECK COULD NOT HAVE CAUGHT ITS OWN MOTIVATING
    FAULT. It compared our in-window export against Axle's settled figure, but
    both are integrated over the SAME hour, so a mis-timed export makes both fall
    together and agree. Against the real 11-Aug-2026 over-run in the ledger -
    7.05 kWh driven, 3.05 of it outside the paid window - that comparison returns
    0.198 kWh, dead centre of the healthy band. These tests are written against
    the REAL figures on disk so that cannot happen again quietly.

    Measured over the eight driven events: healthy is 92.5% to 97.0% of the run
    landing inside the window; 11-Aug was 56.7%."""

    REAL_HEALTHY = [(4.22, 3.992), (4.22, 3.991), (4.23, 4.004), (8.26, 8.009),
                    (4.23, 4.000), (4.32, 3.997), (4.24, 4.000)]
    REAL_FAILURE = (7.05, 3.998)          # 11-Aug-2026, the window did not stop

    def _p(self, events):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.store  = {"settlement_warned": set()}
        p._vpp_ledger_path = MagicMock(return_value="/nonexistent")
        p._summary_for_test = {"events": events}
        return p

    def _ev(self, run=None, ours=None, paid=None, days_ago=2, settled=True,
            in_window=None, start=None):
        st = start or (datetime.now(timezone.utc) - timedelta(days=days_ago)).replace(microsecond=0).isoformat()
        iw = (ours is not None) if in_window is None else in_window
        diff = round(ours - paid, 3) if (iw and ours is not None and paid is not None) else None
        return {"start": st, "start_local": "11 Aug 2026 19:30", "settled": settled,
                "run_kwh": run, "our_kwh": ours, "paid_kwh": paid,
                "diff_kwh": diff, "in_window": iw}

    def _warn(self, p):
        with patch.object(plugin._vpp_ledger, "load_ledger", return_value={}), \
             patch.object(plugin._vpp_ledger, "summarise", return_value=p._summary_for_test), \
             patch.object(plugin, "log") as lg:
            p._check_settlement_divergence()
        return [c.args[0] for c in lg.call_args_list]

    # --- the real data must not cry wolf ---------------------------------
    def test_every_real_healthy_event_is_silent(self):
        for run, ours in self.REAL_HEALTHY:
            p = self._p([self._ev(run=run, ours=ours, paid=ours - 0.005)])
            self.assertEqual(self._warn(p), [], f"run {run} / window {ours} should be silent")

    # --- the fault it exists for, with the real numbers -------------------
    def test_the_real_11_aug_overrun_fires(self):
        """The one genuine timing failure on disk. The OLD check was silent on
        it: diff_kwh is 0.198, inside the healthy 0.127-0.198 band."""
        run, ours = self.REAL_FAILURE
        msgs = self._warn(self._p([self._ev(run=run, ours=ours, paid=3.80)]))
        self.assertEqual(len(msgs), 1)
        self.assertIn("missed its paid hour", msgs[0])
        self.assertIn("57%", msgs[0])
        self.assertIn("3.05 kWh", msgs[0])

    def test_the_old_metric_would_have_been_silent_on_it(self):
        """Pins WHY the design changed, so nobody reverts it. Axle's settled
        figure against ours for that event differs by 0.198 kWh - squarely
        inside the healthy band - while 3.05 kWh went outside the window."""
        run, ours = self.REAL_FAILURE
        self.assertLess(abs(ours - 3.80), 0.2)      # the old gate saw nothing
        self.assertGreater(run - ours, 3.0)          # the real signal was large

    def test_a_big_but_proportionate_gap_does_not_fire(self):
        """BOTH halves of the gate must earn their place. A long event can have a
        large ABSOLUTE gap while still landing almost all of itself inside the
        window - the tails are roughly constant, so a two-hour event's 1.0 kWh
        gap is proportionally the same as an hour's 0.5. Without the fraction
        test the flat kWh alone would fire on a perfectly good event.
        Mutation-proven: dropping the fraction test survived until this case."""
        msgs = self._warn(self._p([self._ev(run=20.0, ours=19.0, paid=18.99)]))
        self.assertEqual(msgs, [], "95% inside is healthy however big the gap")

    def test_a_poor_fraction_on_a_trivial_amount_does_not_fire(self):
        """The other half. A nearly-empty event has a noisy ratio - 80% inside
        of half a kWh is 0.1 kWh adrift and means nothing. Without the absolute
        floor the fraction alone would fire on it.
        Mutation-proven: dropping the floor survived until this case."""
        msgs = self._warn(self._p([self._ev(run=0.50, ours=0.40, paid=0.35)]))
        self.assertEqual(msgs, [], "0.1 kWh adrift is not a missed window")

    def test_a_short_event_is_covered_because_the_gate_is_a_fraction(self):
        """A 30-minute event is worth at most 2 kWh at the DNO cap, so any flat
        kWh threshold big enough to clear the noise would swallow it whole."""
        msgs = self._warn(self._p([self._ev(run=2.10, ours=0.30, paid=0.25)]))
        self.assertEqual(len(msgs), 1)
        self.assertIn("missed its paid hour", msgs[0])

    # --- the founding event, and the floor that would have muted it -------
    def test_the_21_may_shape_is_reported_despite_being_tiny(self):
        """Axle settled 0.036 kWh with no measurement of ours. An earlier draft
        had a `paid > 0.1` floor which muted exactly this - the founding number.
        A settled row means the event was real, however small the payment."""
        msgs = self._warn(self._p([self._ev(ours=None, paid=0.036)]))
        self.assertEqual(len(msgs), 1)
        self.assertIn("never recorded driving", msgs[0])

    def test_a_zero_settlement_we_never_drove_is_still_reported(self):
        self.assertEqual(len(self._warn(self._p([self._ev(ours=None, paid=0.0)]))), 1)

    # --- the other two faults --------------------------------------------
    def test_meters_disagreeing_about_the_same_hour_is_its_own_fault(self):
        msgs = self._warn(self._p([self._ev(run=4.24, ours=4.00, paid=1.50)]))
        self.assertEqual(len(msgs), 1)
        self.assertIn("settled a different amount", msgs[0])

    def test_the_two_real_short_payments_fire(self):
        """3 and 5 December 2026, paid from the inverter's readings: 0.148 and
        0.199 kWh short. Both passed unsaid while the limit was 1.0."""
        for run, ours, paid in ((4.18, 3.895, 3.747), (4.19, 4.007, 3.808)):
            msgs = self._warn(self._p([self._ev(run=run, ours=ours, paid=paid)]))
            self.assertEqual(len(msgs), 1, f"{ours} against {paid} should warn")
            self.assertIn("settled a different amount", msgs[0])

    def test_the_widest_real_meter_settled_gap_is_silent(self):
        """21 November 2026, paid from the house meter, 0.018 kWh apart: the
        widest of the 17 meter-settled events."""
        self.assertEqual(self._warn(self._p([self._ev(run=4.18, ours=3.992, paid=4.01)])), [])

    def test_a_window_we_cannot_verify_is_reported_not_assumed_fine(self):
        """Snapshots lost, so our_kwh fell back to the run total and neither
        other check can speak. Absent is not agreement."""
        msgs = self._warn(self._p([self._ev(run=4.24, ours=4.24, paid=0.04, in_window=False)]))
        self.assertEqual(len(msgs), 1)
        self.assertIn("Cannot tell", msgs[0])

    # --- absent is never a match -----------------------------------------
    def test_an_unsettled_event_we_drove_cleanly_is_silent(self):
        self.assertEqual(self._warn(self._p([self._ev(run=4.24, ours=4.00, paid=None, settled=False)])), [])

    # --- robustness -------------------------------------------------------
    def test_a_naive_timestamp_does_not_abort_the_whole_check(self):
        """A hand-typed drop-file row can carry no offset. Comparing naive to
        aware raises, and the caller swallows it to DEBUG - so one bad row would
        silently stop the guard for every event after it."""
        run, ours = self.REAL_FAILURE
        naive = datetime.now().replace(microsecond=0).isoformat()      # no offset
        msgs = self._warn(self._p([
            self._ev(run=4.24, ours=4.00, paid=3.99, start=naive),
            self._ev(run=run, ours=ours, paid=3.80),
        ]))
        self.assertEqual(len(msgs), 1)
        self.assertIn("missed its paid hour", msgs[0])

    def test_it_warns_once_per_window_not_on_every_scan(self):
        run, ours = self.REAL_FAILURE
        p = self._p([self._ev(run=run, ours=ours, paid=3.80)])
        self.assertEqual(len(self._warn(p)), 1)
        for _ in range(8):
            self.assertEqual(self._warn(p), [])

    def test_old_events_are_out_of_scope(self):
        run, ours = self.REAL_FAILURE
        self.assertEqual(self._warn(self._p([self._ev(run=run, ours=ours, paid=3.80, days_ago=400)])), [])

    def test_it_asks_for_more_than_the_twelve_newest_events(self):
        """summarise() defaults to recent=12 while this looks back 45 days, so a
        busy spell would push an unsettled event off the list before its figure
        arrived."""
        p = self._p([])
        with patch.object(plugin._vpp_ledger, "load_ledger", return_value={}), \
             patch.object(plugin._vpp_ledger, "summarise", return_value={"events": []}) as sm, \
             patch.object(plugin, "log"):
            p._check_settlement_divergence()
        self.assertGreater(sm.call_args.kwargs.get("recent", 12), 100)

    def test_a_broken_ledger_does_not_raise(self):
        p = self._p([])
        with patch.object(plugin._vpp_ledger, "load_ledger", side_effect=RuntimeError("boom")):
            p._check_settlement_divergence()

    def test_the_messages_are_plain_ascii(self):
        run, ours = self.REAL_FAILURE
        for msgs in (self._warn(self._p([self._ev(run=run, ours=ours, paid=3.80)])),
                     self._warn(self._p([self._ev(ours=None, paid=0.036)]))):
            self.assertEqual([c for c in msgs[0] if ord(c) > 127], [])

# ======================================================================
# v5.98.1 — the displayed rate follows the ACTIVE tariff
#
# Found by switching the v5.98.0 Agile override on for real: the status line
# read monitored["tracker"] whatever the tariff was, so on Agile it printed
# "today: Nonep" for ever, and its change-detector compared None against None
# so it went nearly silent. _build_tariff_data had been fixed for exactly this
# and carried a comment warning about it; the log line 40 lines away had not.
# ======================================================================

_AGILE_RATES = {
    "tariff_info": {"tariff_key": "agile", "display_name": "Octopus Agile"},
    "agile":       {"today_p": 16.842},
    "agile_slots": [(datetime(2026, 9, 7, 13, 0, tzinfo=timezone.utc), 16.842)] * 46,
    # The Tracker bucket is NOT filled when Tracker is not active. If it ever is,
    # reading it on Agile shows a price from a tariff the house is not on.
    "tracker":     {},
}
_TRACKER_RATES = {
    "tariff_info": {"tariff_key": "tracker", "display_name": "Octopus Tracker"},
    "tracker":     {"today_p": 29.0115, "tomorrow_p": 26.208},
}


@__import__("dataclasses").dataclass(frozen=True)
class _CoverInputs:
    """The one field the cover swaps, in a real dataclass so `replace` works."""
    pv: object


class TestTheDayBuysOnlyFreeHoursAndAxleCover(unittest.TestCase):
    """5.124.0. CliveS, 27-Sep-2026: the battery is never stopped in the day, and
    the house buys only in free hours or to cover an Axle event."""

    def _owner_fake(self, **store):
        return types.SimpleNamespace(
            store=dict(store), _grid_outage_active=lambda: False,
            _happy_hour_window=lambda: None, _flux_peak_now=lambda: True,
            _power_cut_window_active=lambda: False)

    def test_an_active_cover_makes_flux_stand_aside_even_in_the_peak(self):
        fake = self._owner_fake(event_cover_active=True)
        self.assertIn("Axle", plugin.Plugin._flux_other_owner(fake))
        self.assertEqual(plugin.Plugin._flux_other_owner(self._owner_fake()), "")

    def _window_fake(self, key, start="02:00", end="05:00"):
        tariff = plugin.TariffData(tariff_key=key, cheap_start=start, cheap_end=end)
        return types.SimpleNamespace(_build_tariff_data=lambda: tariff,
                                     logger=logging.getLogger("t"))

    def _at(self, hh, mm=0):
        return datetime(2026, 9, 28, hh, mm, tzinfo=timezone.utc) - timedelta(hours=1)

    def test_a_late_scheduled_charge_is_dropped_on_flux(self):
        fake = self._window_fake("flux")
        missed = plugin.Plugin._scheduled_import_missed_its_window
        self.assertFalse(missed(fake, self._at(2, 0)))
        self.assertFalse(missed(fake, self._at(4, 57)))
        self.assertTrue(missed(fake, self._at(4, 58)))
        self.assertTrue(missed(fake, self._at(4, 59)))
        self.assertTrue(missed(fake, self._at(5, 0)))
        self.assertTrue(missed(fake, self._at(11, 0)))

    def test_tracker_and_agile_schedules_are_left_alone(self):
        for key in ("tracker", "agile", "flexible", "unknown"):
            self.assertFalse(plugin.Plugin._scheduled_import_missed_its_window(
                self._window_fake(key), self._at(11, 0)), key)

    def _cover_fake(self, axle=True, key="flux"):
        return types.SimpleNamespace(
            pluginPrefs={"axleEnabled": axle},
            latest_rates_data={"tariff_info": {"tariff_key": key}},
            latest_inverter_data={"pvPowerWatts": 0, "homePowerWatts": 500,
                                  "gridPowerWatts": 500},
            _flux_inputs=lambda observed, at: _CoverInputs(pv="planner pv"),
            _flux_pv_forecast=lambda cover=False: "cover pv" if cover else "planner pv",
            store={}, logger=logging.getLogger("t"))

    def _cover(self, active):
        now = datetime.now(timezone.utc)
        return plugin._flux_strategy.EventCover(
            active=active, buy_kwh=5.0, target_pct=60.0, start_by=now,
            deadline=now + timedelta(hours=1), event_start=now + timedelta(hours=2),
            needed_kwh=20.0, arriving_kwh=15.0, reason="the test event needs it")

    def test_an_active_cover_sets_the_flag_and_logs_once(self):
        fake = self._cover_fake()
        with patch.object(plugin._flux_strategy, "event_cover",
                          return_value=self._cover(True)), \
             patch.object(plugin._flux_strategy, "in_window", return_value=False), \
             patch.object(plugin, "log") as logged:
            got = plugin.Plugin._event_cover(fake, 30.0)
            plugin.Plugin._event_cover(fake, 30.0)
        self.assertTrue(got.active)
        self.assertTrue(fake.store["event_cover_active"])
        self.assertEqual(logged.call_count, 1)
        self.assertIn("Buying now", logged.call_args[0][0])

    def test_the_cover_reads_the_unfloored_forecast(self):
        # 5.125.4: the cover must not count on 60% of a bright forecast on a dark day.
        fake = self._cover_fake()
        seen = {}
        def capture(inputs, avoid_peak=True):
            seen["pv"] = inputs.pv
            return None
        with patch.object(plugin._flux_strategy, "event_cover", side_effect=capture), \
             patch.object(plugin._flux_strategy, "in_window", return_value=False):
            plugin.Plugin._event_cover(fake, 30.0)
        self.assertEqual(seen["pv"], "cover pv")

    def _track_fake(self, ratio, actual, forecast, date_ok=True):
        return types.SimpleNamespace(store={
            "pv_track_date": plugin._local_today_str() if date_ok else "1999-01-01",
            "pv_track_ratio": ratio, "pv_track_actual_kwh": actual,
            "pv_track_forecast_kwh": forecast})

    def test_the_cover_factor_has_no_sixty_percent_floor(self):
        dark = self._track_fake(0.18, 1.8, 10.0)
        self.assertAlmostEqual(plugin.Plugin._cover_track_factor(dark), 0.18, places=3)
        f, _r = plugin._pv_tracking_factor(1.8, 10.0)
        self.assertAlmostEqual(f, 0.6, places=3, msg="the manager keeps its floor")

    def test_the_cover_factor_is_one_until_the_day_can_be_judged(self):
        self.assertEqual(plugin.Plugin._cover_track_factor(self._track_fake(None, 0.1, 0.5)), 1.0)
        self.assertEqual(plugin.Plugin._cover_track_factor(
            self._track_fake(0.18, 1.8, 10.0, date_ok=False)), 1.0)

    def test_no_axle_means_no_cover(self):
        fake = self._cover_fake(axle=False)
        with patch.object(plugin._flux_strategy, "event_cover",
                          return_value=self._cover(True)):
            self.assertIsNone(plugin.Plugin._event_cover(fake, 30.0))
        self.assertFalse(fake.store["event_cover_active"])

    def test_the_cheap_window_is_left_to_the_flux_charge(self):
        fake = self._cover_fake()
        with patch.object(plugin._flux_strategy, "event_cover",
                          return_value=self._cover(True)) as cover, \
             patch.object(plugin._flux_strategy, "in_window", return_value=True):
            self.assertIsNone(plugin.Plugin._event_cover(fake, 30.0))
        cover.assert_not_called()

    def test_a_failure_means_no_cover_never_an_exception(self):
        fake = self._cover_fake()
        with patch.object(plugin._flux_strategy, "event_cover",
                          side_effect=RuntimeError("boom")), \
             patch.object(plugin._flux_strategy, "in_window", return_value=False):
            self.assertIsNone(plugin.Plugin._event_cover(fake, 30.0))
        self.assertFalse(fake.store["event_cover_active"])


class TestFluxForecastFollowsTheDay(unittest.TestCase):
    """5.125.3: the Flux planner and the Axle cover read today's forecast with the
    day's measured tracking factor, as the manager does."""

    def _fake(self, track):
        today = plugin._london_today()
        buckets = {f"{today:%Y-%m-%d} {h:02d}:00:00": 2000.0 for h in range(8, 18)}
        tomorrow = today + timedelta(days=1)
        buckets.update({f"{tomorrow:%Y-%m-%d} {h:02d}:00:00": 2000.0 for h in range(8, 18)})
        return types.SimpleNamespace(
            latest_forecast_data={"_hourly_p50_today": buckets, "biasFactor": 1.0,
                                  "biasFactorToday": 1.0, "biasFactorTomorrow": 1.0},
            store={"pv_track_factor": track}, logger=logging.getLogger("t"))

    def _kwh(self, fake, day_offset):
        pv = plugin.Plugin._flux_pv_forecast(fake)
        tz = plugin._london_tz()
        d = plugin._london_today() + timedelta(days=day_offset)
        a = datetime(d.year, d.month, d.day, 0, tzinfo=tz).astimezone(timezone.utc)
        return pv.kwh_between(a, a + timedelta(days=1))

    def test_a_dull_day_scales_todays_forecast(self):
        self.assertAlmostEqual(self._kwh(self._fake(0.6), 0),
                               0.6 * self._kwh(self._fake(1.0), 0), places=6)

    def test_tomorrow_is_left_alone(self):
        self.assertAlmostEqual(self._kwh(self._fake(0.6), 1),
                               self._kwh(self._fake(1.0), 1), places=6)

    def test_a_missing_or_nonsense_factor_is_ignored(self):
        base = self._kwh(self._fake(1.0), 0)
        for bad in (None, 0, -1, float("nan"), "x"):
            self.assertAlmostEqual(self._kwh(self._fake(bad), 0), base, places=6, msg=bad)


class TestNoTrackerGuessBeforeTheFirstRefresh(unittest.TestCase):
    """5.124.0. Straight after a restart the first plan ran before the first rate
    refresh, and the tariff fell back to Tracker, so a Flux house got a flat-rate
    plan ("tariff=tracker" in the audit, 17 and 27-Sep-2026). CliveS: "we will
    never be using Tracker again so it should not be the default tariff". With
    nothing fetched the tariff is UNKNOWN, which plans self consumption only."""

    def _build(self, rates):
        fake = types.SimpleNamespace(latest_rates_data=rates,
                                     _rates_for_tariff=plugin.Plugin._rates_for_tariff)
        return plugin.Plugin._build_tariff_data(fake)

    def test_nothing_fetched_is_unknown_not_tracker(self):
        self.assertEqual(self._build({}).tariff_key, "unknown")

    def test_a_fetched_tariff_is_still_used(self):
        t = self._build({"tariff_info": {"tariff_key": "flux"},
                         "flux": {"cheap_start": "02:00", "cheap_end": "05:00"}})
        self.assertEqual(t.tariff_key, "flux")
        self.assertEqual(t.cheap_start, "02:00")

    def test_unknown_never_shows_a_tracker_price(self):
        self.assertEqual(plugin.Plugin._rates_for_tariff("unknown", _TRACKER_RATES),
                         (None, None))

    def test_the_decision_engine_default_is_unknown(self):
        import battery_manager
        self.assertEqual(battery_manager.TariffData().tariff_key, "unknown")

    def test_no_tariff_lookup_in_plugin_defaults_to_tracker(self):
        import _plugin_source
        tree = _plugin_source.plugin_tree()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get" and len(node.args) == 2
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "tariff_key"
                    and isinstance(node.args[1], ast.Name)):
                self.assertNotEqual(node.args[1].id, "TARIFF_TRACKER",
                                    f"line {node.lineno} guesses Tracker")


class TestRatesFollowActiveTariff(unittest.TestCase):

    def test_agile_shows_the_current_half_hour_not_tracker(self):
        today, tomorrow = plugin.Plugin._rates_for_tariff("agile", _AGILE_RATES)
        self.assertAlmostEqual(today, 16.842)
        self.assertIsNone(tomorrow, "Agile has no single tomorrow rate")

    def test_agile_never_reads_the_tracker_bucket(self):
        # The dangerous case: Tracker data present while Agile is active.
        rates = dict(_AGILE_RATES, tracker={"today_p": 29.0115, "tomorrow_p": 26.208})
        today, tomorrow = plugin.Plugin._rates_for_tariff("agile", rates)
        self.assertAlmostEqual(today, 16.842)
        self.assertNotAlmostEqual(today, 29.0115)
        self.assertIsNone(tomorrow)

    def test_tracker_still_shows_both_days(self):
        today, tomorrow = plugin.Plugin._rates_for_tariff("tracker", _TRACKER_RATES)
        self.assertAlmostEqual(today, 29.0115)
        self.assertAlmostEqual(tomorrow, 26.208)

    def test_flexible_is_flat_so_tomorrow_is_none(self):
        rates = {"flexible": {"today_p": 24.5}, "tracker": {"today_p": 29.0}}
        today, tomorrow = plugin.Plugin._rates_for_tariff("flexible", rates)
        self.assertAlmostEqual(today, 24.5)
        self.assertIsNone(tomorrow)

    def test_absent_rates_give_none_not_a_wrong_number(self):
        for key in ("agile", "tracker", "flexible"):
            today, tomorrow = plugin.Plugin._rates_for_tariff(key, {})
            self.assertIsNone(today, key)
            self.assertIsNone(tomorrow, key)

    def test_build_tariff_data_and_the_log_line_share_one_owner(self):
        # Both must go through _rates_for_tariff or they drift apart again, which
        # is the whole bug. Assert the source calls it exactly twice.
        import _plugin_source
        src = _plugin_source.plugin_source()
        # FOUR call sites as of v5.109.0: _build_tariff_data, the status log line,
        # _update_tariff_device and get_dashboard_data (which read the Tracker
        # bucket on Flux until the post-deployment fix). Deliberately exact — it
        # went 2 -> 3 -> 4 and the guard caught each, which is the point of it.
        # FIVE from 5.149.0: _house_cost_prices prices the house energy ledger.
        self.assertEqual(src.count("self._rates_for_tariff("), 5,
                         "_build_tariff_data, the status line, the tariff device, "
                         "the dashboard and the house cost ledger must all use the helper")
        self.assertNotIn('tracker    = monitored.get("tracker", {})', src,
                         "the status line must not read the Tracker bucket directly")


class TestTheTariffLineSpeaksOfTomorrowOnlyWhereThereIsOnePrice(unittest.TestCase):
    """5.154.4: on Flux the line said "tomorrow not published yet" every time it was
    written, 25 times in four days, with the next day's prices in hand each evening."""

    def _line(self, key, block, agile_slots=()):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger, p.debug, p.store, p._state_lock = MagicMock(), False, {}, threading.RLock()
        p.pluginPrefs, p.latest_rates_data = {"solarOverflowShadowEnabled": False}, {}
        p.octopus = MagicMock()
        p.octopus.get_current_tariff.return_value = {
            "tariff_key": key, "display_name": "The tariff", "product_code": "CODE"}
        p.octopus.get_all_monitored_rates.return_value = {key: block, "agile_slots": list(agile_slots)}
        for name in ("_schedule_octopus_retry", "_flux_enabled", "_refresh_flux_rates", "_export_rate_now_p",
                     "_update_tariff_device", "_write_tariff_schedule_variables"):
            setattr(p, name, MagicMock(return_value=None))
        with patch.object(plugin, "log") as log:
            p._refresh_octopus_rates()
        return [call.args[0] for call in log.call_args_list]

    def test_each_kind_of_tariff(self):
        bands = {"cheap_p": 25.627, "standard_p": 25.627, "peak_p": 25.627, "cheap_start": "02:00",
                 "cheap_end": "05:00", "peak_start": "16:00", "peak_end": "19:00"}
        head = "[Octopus] Tariff: The tariff (CODE) - "
        for key, block, tail in (
                ("flux", bands, "now 25.627p"), ("go", bands, "now 25.627p"),
                ("flexible", {"today_p": 24.5}, "now 24.500p"),
                ("flux", {}, "no price read yet"), ("unknown", {}, "no price read yet"),
                ("agile", {"today_p": 18.543}, "now 18.543p (this half-hour), 0 slots held"),
                ("tracker", {"today_p": 21.0, "tomorrow_p": 19.5}, "today 21.000p, tomorrow 19.500p"),
                ("tracker", {"today_p": 21.0}, "today 21.000p, tomorrow not published yet")):
            self.assertEqual(self._line(key, block), [head + tail], (key, block))


class TestAgileStatusLineDoesNotFlood(unittest.TestCase):
    """On Agile the price moves every half hour, so it must not gate the log line."""

    # Drives the REAL guard. The first version of this class re-implemented it
    # locally, so a mutation of the shipped code survived untouched.
    _changed = staticmethod(plugin.Plugin._tariff_line_changed)

    def test_agile_price_change_alone_does_not_log(self):
        self.assertFalse(self._changed("agile", 21.5, "agile", 16.842))

    def test_agile_still_logs_when_the_tariff_key_changes(self):
        self.assertTrue(self._changed("agile", 16.842, "tracker", 29.0115))

    def test_tracker_still_logs_on_its_daily_rate_change(self):
        self.assertTrue(self._changed("tracker", 26.208, "tracker", 29.0115))

    def test_tracker_does_not_log_when_nothing_moved(self):
        self.assertFalse(self._changed("tracker", 29.0115, "tracker", 29.0115))


# ======================================================================
# v5.98.2 — the tariff DEVICE follows the active tariff too, and absent is blank
#
# The live Agile rehearsal showed the Tariff Monitor device carrying
# rateToday = 'None' (the string) while the Battery Manager beside it
# correctly showed 18.543. Third site of the same Tracker-bucket read.
# ======================================================================


class TestTariffDeviceShowsTheActiveTariff(unittest.TestCase):

    def test_absent_rate_is_blank_not_the_word_none(self):
        self.assertEqual(plugin.Plugin._rate_str(None), "")

    def test_a_real_rate_survives(self):
        self.assertEqual(plugin.Plugin._rate_str(18.543), "18.543")

    def test_zero_is_a_price_not_an_absence(self):
        # A negative-price Agile slot can legitimately settle at exactly zero.
        self.assertEqual(plugin.Plugin._rate_str(0), "0")
        self.assertEqual(plugin.Plugin._rate_str(0.0), "0.0")

    def test_negative_agile_price_survives(self):
        self.assertEqual(plugin.Plugin._rate_str(-4.53), "-4.53")

    def test_the_device_never_writes_the_string_none(self):
        # The shape that produced it: str(d.get(k, "")) where the key holds None.
        import _plugin_source
        body = _plugin_source.method_source("_update_tariff_device")
        # Match the BARE str() form only. A naive 'str(tracker.get(' also matches
        # the CORRECT `_rate_str(tracker.get(` — a guard that fails on the fix it
        # is guarding, which is the source-text-scanning trap.
        self.assertNotIn('"value": str(', body,
                         "a bare str() writes the word None for an absent rate")
        self.assertIn("self._rates_for_tariff(", body,
                      "the device must ask the same owner as the log line")
        self.assertEqual(body.count("self._rate_str("), 11,
                         "every rate field on the device goes through _rate_str")



class TestExportIsDaylight(unittest.TestCase):
    """_export_is_daylight — the daylight question asked at DRIVE time.

    _drive_vpp_export used to read store["vpp_is_daytime"], a flag only the VPP
    state machine ever writes, so every other caller steered on a value left over
    from the last VPP window. Live cost 07-Sep-2026: a Saving Session drove 0x06
    with the sun 1h42m off setting and the array read 0 W for 57 minutes.
    """

    FCAST = None   # set in setUp from the shared solar-day fixture

    def setUp(self):
        self.FCAST = TestDriveVppExport.solar_day_forecast()

    def _mk(self, forecast, latched=None):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.latest_forecast_data = forecast
        p.store = {} if latched is None else {"vpp_is_daytime": latched}
        return p

    def test_noon_is_daylight(self):
        p = self._mk(self.FCAST)
        self.assertTrue(p._export_is_daylight(TestDriveVppExport.NOON))

    def test_past_dusk_is_dark(self):
        p = self._mk(self.FCAST)
        self.assertFalse(p._export_is_daylight(TestDriveVppExport.MIDNIGHT))

    def test_before_dawn_is_dark(self):
        """05:00 BST, three hours before the first generating slot."""
        p = self._mk(self.FCAST)
        self.assertFalse(p._export_is_daylight(
            datetime(2026, 9, 7, 4, 0, tzinfo=timezone.utc)))

    def test_a_stale_latched_flag_cannot_make_night_into_day(self):
        """THE 07-Sep-2026 FAULT, inverted. The clock decides; the flag is ignored."""
        p = self._mk(self.FCAST, latched=True)
        self.assertFalse(p._export_is_daylight(TestDriveVppExport.MIDNIGHT))

    def test_a_stale_latched_flag_cannot_make_day_into_night(self):
        """The 07-Sep-2026 fault as it actually happened: latched False in daylight."""
        p = self._mk(self.FCAST, latched=False)
        self.assertTrue(p._export_is_daylight(TestDriveVppExport.NOON))

    def test_no_forecast_assumes_daylight(self):
        """Unknown resolves to daylight: 0x05 at night behaves as 0x06, but 0x06 in
        daylight curtails the array. The costs are not symmetric, so nor is the guess."""
        for empty in ({}, None, {"_dawn_times": {}, "_hourly_p50_today": {}}):
            with self.subTest(forecast=empty):
                p = self._mk(empty)
                self.assertTrue(p._export_is_daylight(TestDriveVppExport.MIDNIGHT))

    def test_a_forecast_with_no_solar_that_day_is_dark(self):
        """A forecast that HAS data and says no sun is a real answer, not an absence.

        Dated on NOON's own day since the 06-12-2026 review: it was dated 1 January
        against a September clock, which is a forecast eight months old, and that
        is now unknown (daylight), the fault finding 45 describes."""
        p = self._mk({"_dawn_times": {"2026-09-07": None},
                      "_hourly_p50_today": {"2026-09-07 12:00:00": 0}})
        self.assertFalse(p._export_is_daylight(TestDriveVppExport.NOON))

    def test_a_broken_forecast_assumes_daylight(self):
        """An exception must not fall through to the mode that curtails."""
        p = self._mk(self.FCAST)
        p._event_is_daytime = MagicMock(side_effect=ValueError("boom"))
        self.assertTrue(p._export_is_daylight(TestDriveVppExport.NOON))


class TestDriveVppExportUsesTheClockNotTheLatch(unittest.TestCase):
    """The end-to-end shape of the 07-Sep-2026 curtailment: a Saving Session calling
    the shared driver with whatever vpp_is_daytime the last VPP window left."""

    def _mk(self, latched, now, pv_w=0, home_w=900):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.modbus = MagicMock()
        p.logger = MagicMock()
        p.latest_inverter_data = {"pvPowerWatts": pv_w, "homePowerWatts": home_w}
        p.latest_forecast_data = TestDriveVppExport.solar_day_forecast()
        p.pluginPrefs = {"inverterMaxKw": "10.0", "maxExportKw": "4.0"}
        p.store = {"export_active": True, "vpp_is_daytime": latched,
                   "vpp_export_submode": None, "vpp_bank_charge_cap_w": -1}
        p._trigger_event = lambda *a, **k: None
        p._now = now
        return p

    def test_daylight_with_a_stale_dark_latch_uses_0x05(self):
        """07-Sep-2026 exactly: latch False, sun up, low PV. Must NOT pick night_export
        — 0x06 in daylight is what took the array to zero for 57 minutes."""
        p = self._mk(latched=False, now=TestDriveVppExport.NOON, pv_w=930)
        p._drive_vpp_export(p._now)
        p.modbus.daytime_export.assert_called_once()
        p.modbus.night_export.assert_not_called()

    def test_dark_with_a_stale_daylight_latch_uses_0x06(self):
        """The mirror, which is how the flag sits on disk right now (True, from an
        evening window). Must not claim daylight at half past midnight."""
        p = self._mk(latched=True, now=TestDriveVppExport.MIDNIGHT)
        p._drive_vpp_export(p._now)
        p.modbus.night_export.assert_called_once()
        p.modbus.daytime_export.assert_not_called()

    def test_daylight_with_ample_pv_still_banks(self):
        """Bank-surplus is unaffected by the change — it never consulted the latch."""
        p = self._mk(latched=False, now=TestDriveVppExport.NOON, pv_w=9630, home_w=678)
        p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_submode"], "bank")
        p.modbus.set_self_consumption.assert_called_once()


class TestDrivenExportOwnsRegisters(unittest.TestCase):
    """_driven_export_owns_registers — which windows the verify loop must keep out of."""

    def _mk(self, **store):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = store
        return p

    def test_vpp_active_owns_them(self):
        self.assertTrue(self._mk(vpp_state=plugin.VPP_ACTIVE)._driven_export_owns_registers())

    def test_vpp_pre_charging_owns_them(self):
        self.assertTrue(
            self._mk(vpp_state=plugin.VPP_PRE_CHARGING)._driven_export_owns_registers())

    def test_a_saving_session_owns_them(self):
        """THE FIX. vpp_state is IDLE through a session, so the old test saw nothing."""
        self.assertTrue(self._mk(vpp_state=plugin.VPP_IDLE,
                                 saving_session_export_active=True
                                 )._driven_export_owns_registers())

    def test_an_idle_plugin_does_not(self):
        self.assertFalse(self._mk(vpp_state=plugin.VPP_IDLE,
                                  saving_session_export_active=False
                                  )._driven_export_owns_registers())

    def test_an_empty_store_does_not(self):
        self.assertFalse(self._mk()._driven_export_owns_registers())


class TestVerifyLeavesASavingSessionAlone(unittest.TestCase):
    """_verify_ems_registers must not 'correct' the mode or the limits a Saving
    Session is deliberately holding.

    Without the fix it read expected_mode 0x06 from export_active and overwrote the
    driver's 0x05 (or 0x02) inside 60 seconds, then put the pinned charge cap back to
    inverter max — and _drive_vpp_export only writes the mode on a sub-mode CHANGE,
    so nothing healed it. A silently unpaid window.
    """

    def _mk(self, ems_mode, charge_w, session=True, submode="discharge"):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.pluginPrefs = {"inverterMaxKw": "10.0", "batteryHealthCutoff": "1.0"}
        p.store = {
            "vpp_state": plugin.VPP_IDLE,
            "saving_session_export_active": session,
            "export_active": True,
            "vpp_export_submode": submode,
            "vpp_export_mode": ems_mode,
            "vpp_bank_charge_cap_w": -1,
            "vpp_is_daytime": True,
            "solar_overflow_active": False,
            "vpp_cutoff_raised": False,
            "flood_prev_target_soc": None,
            "import_charge_cutoff_pct": None,
            "import_active": False,
        }
        m = p.modbus = MagicMock()
        m.connected = True
        m.read_ems_mode.return_value        = ems_mode
        m.read_discharge_limit.return_value = 10000
        m.read_charge_limit.return_value    = charge_w
        m.read_discharge_cutoff.return_value = 1.0
        m.read_charge_cutoff.return_value    = 100.0
        return p

    def test_daytime_discharge_mode_is_left_alone(self):
        """0x05 + charge pinned 0 — the sub-mode the stale flag SHOULD have picked
        on 07-Sep. Nothing may write the mode or reopen the charge limit."""
        p = self._mk(ems_mode=0x05, charge_w=0)
        p._verify_ems_registers()
        p.modbus.set_remote_ems_mode.assert_not_called()
        p.modbus.set_charge_limit.assert_not_called()
        p.modbus.set_discharge_limit.assert_not_called()

    def test_bank_mode_is_left_alone(self):
        """0x02 + a charge cap IS the export mechanism in bank. Forcing 0x06 here
        drains the battery and curtails the roof at the same time."""
        p = self._mk(ems_mode=0x02, charge_w=4952, submode="bank")
        p.store["vpp_bank_charge_cap_w"] = 4952
        p._verify_ems_registers()
        p.modbus.set_remote_ems_mode.assert_not_called()
        p.modbus.set_charge_limit.assert_not_called()

    def test_without_a_session_the_mode_is_still_corrected(self):
        """The guard must not go so wide it stops verify doing its job. No session,
        export_active True, inverter drifted to 0x02 -> corrected back to 0x06."""
        p = self._mk(ems_mode=0x02, charge_w=10000, session=False)
        p._verify_ems_registers()
        p.modbus.set_remote_ems_mode.assert_called_once_with(0x06)

    def test_a_session_export_is_actually_verified(self):
        """Left alone is not the same as unwatched: a charge limit that drifted off
        the pinned 0 under 0x05 must be re-asserted, because an open charge limit in
        0x05 banks PV instead of selling it (the v5.29.0 failure)."""
        p = self._mk(ems_mode=0x05, charge_w=10000)
        p._verify_ems_registers()
        p.modbus.set_charge_limit.assert_called_once_with(0, quiet=True)

    def test_a_session_mode_drift_is_re_asserted(self):
        """The inverter fell out of 0x05 on its own — put it back."""
        p = self._mk(ems_mode=0x05, charge_w=0)
        p.modbus.read_ems_mode.return_value = 0x02      # drifted
        p._verify_ems_registers()
        p.modbus.set_remote_ems_mode.assert_called_once_with(0x05)


class TestSavingSessionClaimsTheDriverState(unittest.TestCase):
    """A Saving Session must reset vpp_export_submode on entry, as VPP entry does.

    _drive_vpp_export writes the mode register ONLY on a sub-mode change, so a
    session inheriting "discharge" from the previous window writes nothing at all
    and 'exports' in whatever mode the last hand-back left — 0x02, self-consumption.
    Asserted from the parsed tree because the branch sits inside _evaluate_and_act,
    which needs a whole live plugin to reach.
    """

    @staticmethod
    def _saving_session_branch():
        import _plugin_source
        tree = _plugin_source.plugin_tree()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            if not (isinstance(node.left, ast.Name) and node.left.id == "action"):
                continue
            for c in node.comparators:
                if isinstance(c, ast.Name) and c.id == "ACTION_SAVING_SESSION":
                    return node
        return None

    def test_the_branch_is_found(self):
        """A search that matches nothing passes every assertion after it."""
        self.assertIsNotNone(self._saving_session_branch())

    def test_entry_resets_the_driver_submode_before_driving(self):
        import ast
        cmp_node = self._saving_session_branch()
        # The enclosing `elif action == ACTION_SAVING_SESSION:` body.
        import _plugin_source
        tree = _plugin_source.plugin_tree()
        body = None
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and node.test is cmp_node:
                body = node.body
        if body is None:
            for node in ast.walk(tree):
                if isinstance(node, ast.If) and ast.dump(node.test) == ast.dump(cmp_node):
                    body = node.body
        self.assertIsNotNone(body, "could not reach the branch body")
        assigned = set()
        drive_seen = []
        for stmt in body:
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Assign):
                    for tgt in sub.targets:
                        if (isinstance(tgt, ast.Subscript)
                                and isinstance(tgt.slice, ast.Constant)):
                            assigned.add(tgt.slice.value)
                if (isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "_drive_vpp_export"):
                    drive_seen.append(sub)
        self.assertIn("vpp_export_submode", assigned)
        self.assertIn("vpp_bank_charge_cap_w", assigned)
        self.assertTrue(drive_seen, "the branch no longer drives the export")


# ======================================================================
# Automatic opt-in to Saving Sessions (10-Sep-2026)
# ======================================================================
# Joining is ONE-WAY: the Kraken schema has joinSavingSessionsEvent and no
# counterpart to leave (introspected against the live API). So the guards on
# WHICH events may be joined are the load-bearing part of this feature, and
# every one of them is asserted here from both sides.

class TestHappyHourTokenBudget(unittest.TestCase):
    """v5.107.0 — do not earn a token that cannot become an hour he will use.

    CliveS, 15-09-2026: "I intend to leave the free hour slots until we have a low
    solar day as topping up when solar is good defeats the object, it takes 2 tokens
    for 1 happy hour and these need to be used by 1 november so can you make sure i
    do not have a saving session if the number of tokens would be too many to use
    before the 1 november"

    Every date here is explicit. The scheme's end is a real calendar fact and a test
    that reads the clock would change its own verdict as the deadline approached.
    """

    from datetime import date as _date

    def _plugin(self, tokens=None, prefs=None):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"happy_hour_tokens": tokens}
        p.pluginPrefs = prefs or {}
        p.logger = MagicMock()
        return p

    # ── the slot count ─────────────────────────────────────────────────────
    def test_slots_counts_two_per_remaining_weekend(self):
        # Tue 15 Sep 2026 -> weekends of 19/20 Sep to 6/7 Feb = 21 weekends, then the
        # lone Saturday 13 Feb (14 Feb itself is excluded) = 22 weekends, 2 hours each.
        self.assertEqual(plugin.Plugin.happy_hour_slots_left(self._date(2026, 9, 15)), 44)

    def test_a_saturday_and_the_sunday_after_it_are_one_weekend(self):
        # Sat 31 Oct and Sun 1 Nov are ONE weekend, so they must not count as two.
        # From Fri 30 Oct: that weekend, then 7/8 Nov to 6/7 Feb = 14 more, then the
        # lone Saturday 13 Feb = 16 weekends, 2 hours each.
        self.assertEqual(plugin.Plugin.happy_hour_slots_left(self._date(2026, 10, 30)), 32)

    def test_the_end_date_is_exclusive(self):
        # 14 Feb 2027 is a Sunday and is excluded; Sat 13 Feb is still a usable weekend day.
        self.assertEqual(plugin.Plugin.happy_hour_slots_left(self._date(2027, 2, 13)), 2)
        self.assertEqual(plugin.Plugin.happy_hour_slots_left(self._date(2027, 2, 14)), 0)
        self.assertEqual(plugin.Plugin.happy_hour_slots_left(self._date(2027, 3, 1)), 0)

    # ── the verdict ────────────────────────────────────────────────────────
    def test_a_session_is_worth_joining_with_room_to_spare(self):
        p = self._plugin(tokens=3)
        worth, why = p._happy_hour_token_verdict(self._date(2026, 9, 20),
                                                 now_local=self._date(2026, 9, 15))
        self.assertTrue(worth, why)

    def test_the_exact_case_clives_asked_for(self):
        """Enough tokens already for every hour he expects to use -> refuse.

        He states the realistic figure, because the derived maximum (14 hours over
        7 weekends) never binds and he will only spend an hour on a low-solar day.
        Two hours wanted = 4 tokens; holding 4, another is waste.
        """
        p = self._plugin(tokens=4, prefs={"happyHourUsableHours": "2"})
        worth, why = p._happy_hour_token_verdict(self._date(2026, 9, 20),
                                                 now_local=self._date(2026, 9, 15))
        self.assertFalse(worth)
        self.assertIn("already hold 4 tokens", why)
        self.assertIn("2 hours", why)

    def test_one_token_short_of_the_budget_still_joins(self):
        p = self._plugin(tokens=3, prefs={"happyHourUsableHours": "2"})
        worth, _ = p._happy_hour_token_verdict(self._date(2026, 9, 20),
                                               now_local=self._date(2026, 9, 15))
        self.assertTrue(worth)

    def test_a_stated_budget_can_never_exceed_the_slots_that_exist(self):
        """Typing 50 does not conjure weekends.

        From Mon 8 Feb 2027 only Sat 13 Feb remains — one weekend, two hours — so a
        stated 50 is capped at 2 and eight tokens are already too many. The session
        itself is on the 8th and credits on the 13th, which still settles in time,
        so this exercises the budget leg and not the deadline one.
        """
        p = self._plugin(tokens=8, prefs={"happyHourUsableHours": "50"})
        worth, why = p._happy_hour_token_verdict(self._date(2027, 2, 8),
                                                 now_local=self._date(2027, 2, 8))
        self.assertFalse(worth)
        self.assertIn("2 hours", why)
        self.assertIn("already hold 8 tokens", why)

    def test_a_session_settling_too_late_is_refused_whatever_the_balance(self):
        """Octopus take about 3 working days, and bookings close before the weekend.

        A session on Thu 11 Feb 2027 credits around Tue 16 Feb, after the scheme
        has ended on 14 February.
        """
        p = self._plugin(tokens=0)
        worth, why = p._happy_hour_token_verdict(self._date(2027, 2, 11),
                                                 now_local=self._date(2027, 2, 8))
        self.assertFalse(worth)
        self.assertIn("too late", why)

    def test_after_the_scheme_ends_nothing_is_worth_joining(self):
        p = self._plugin(tokens=0)
        worth, why = p._happy_hour_token_verdict(self._date(2027, 2, 16),
                                                 now_local=self._date(2027, 2, 15))
        self.assertFalse(worth)
        self.assertIn("ended", why)

    def test_an_unknown_balance_never_refuses(self):
        """Octopus not reporting a balance is not evidence of a full one.

        Refusing on a missing number would silently stop joining sessions for a
        reason nobody could see — the failure this whole release keeps meeting.
        """
        p = self._plugin(tokens=None, prefs={"happyHourUsableHours": "1"})
        worth, _ = p._happy_hour_token_verdict(self._date(2026, 9, 20),
                                               now_local=self._date(2026, 9, 15))
        self.assertTrue(worth)

    def test_a_zero_token_cost_disables_the_arithmetic_not_the_joining(self):
        p = self._plugin(tokens=99, prefs={"happyHourTokensRequired": "0",
                                           "happyHourUsableHours": "1"})
        worth, _ = p._happy_hour_token_verdict(self._date(2026, 9, 20),
                                               now_local=self._date(2026, 9, 15))
        self.assertTrue(worth)

    def test_a_garbled_budget_falls_back_to_the_derived_maximum(self):
        p = self._plugin(tokens=4, prefs={"happyHourUsableHours": "not a number"})
        worth, _ = p._happy_hour_token_verdict(self._date(2026, 9, 20),
                                               now_local=self._date(2026, 9, 15))
        self.assertTrue(worth, "4 tokens against a derived 14 hours is not a refusal")


class TestSessionsForOtherRegionsStaySilent(unittest.TestCase):
    """CliveS, 17-Sep-2026: "if it does not concern us then we don't need to be told."

    EVENT_77 (6pm, regions 8-12) produced a push, a warning and an amber Dashboards
    chip for an account in region F (4) that Octopus refused to let join.
    """
    NOW = datetime(2026, 9, 17, 12, 0, tzinfo=timezone.utc)

    def _stub(self, store=None, region_id=4):
        stub = TestCheckSavingSessions._Stub({}, store=store,
                                             prefs={"savingSessionAutoJoin": True})
        stub.octopus.saving_session_region_id = region_id
        stub.octopus.join_saving_session_event.return_value = {
            "ok": False, "already": False, "permanent": True,
            "reason": "Octopus refused (OE-1308): Account's region is outside of the "
                      "target regions for this event."}
        return stub

    def _event(self, code, regions, hours=5, joined=False):
        start = datetime.now(timezone.utc) + timedelta(hours=hours)
        return {"id": code[-2:], "code": code, "start_at": start,
                "end_at": start + timedelta(hours=1), "reward_per_kwh_points": 68,
                "direction": "TURN_DOWN", "joined": joined, "capacity": "AVAILABLE",
                "target_regions": regions}

    def _run(self, stub, events):
        stub.octopus.get_saving_sessions.return_value = {
            "has_joined": True, "events": events, "token_balance": 1}
        plugin.Plugin._check_saving_sessions(stub)
        return stub

    def test_another_regions_session_sends_nothing_and_is_not_displayed(self):
        stub = self._run(self._stub(), [self._event("EVENT_77", [8, 9, 10, 11, 12])])
        self.assertEqual(stub.sent, [])
        stub.octopus.join_saving_session_event.assert_not_called()
        self.assertEqual(stub.store["saving_sessions_upcoming"], [])
        self.assertEqual(stub.store["saving_sessions_next_start"], "")

    def test_our_regions_session_is_still_announced_and_shown(self):
        stub = self._stub()
        stub.octopus.join_saving_session_event.return_value = {
            "ok": False, "already": False, "permanent": False, "reason": "network"}
        self._run(stub, [self._event("EVENT_76", [3, 4, 5, 6, 7])])
        self.assertEqual(len(stub.sent), 1)
        self.assertEqual(len(stub.store["saving_sessions_upcoming"]), 1)

    def test_an_all_regions_or_unlisted_session_counts_as_ours(self):
        for regions in ([], None):
            with self.subTest(regions=regions):
                stub = self._stub()
                stub.octopus.join_saving_session_event.return_value = {
                    "ok": False, "already": False, "permanent": False, "reason": "x"}
                self._run(stub, [self._event("EVENT_80", regions)])
                self.assertEqual(len(stub.store["saving_sessions_upcoming"]), 1)

    def test_an_unknown_account_region_never_hides_a_session(self):
        stub = self._stub(region_id=None)
        stub.octopus.join_saving_session_event.return_value = {
            "ok": False, "already": False, "permanent": False, "reason": "x"}
        self._run(stub, [self._event("EVENT_77", [8, 9])])
        self.assertEqual(len(stub.store["saving_sessions_upcoming"]), 1)

    def test_a_region_refusal_is_remembered_and_then_silent(self):
        """Octopus is the last word: if it refuses on region, stop announcing it."""
        stub = self._stub()
        # The join is asked on a pinned date. On the real clock, from late
        # October the Happy Hour token check refuses before any join is tried,
        # so nothing is refused and this test failed of its own accord
        # (28-10-2026). The announcement half runs on the real clock, because
        # _check_saving_sessions drops a session whose start has passed.
        ev = self._event("EVENT_90", [4, 5])       # list says ours; Octopus says not
        pinned = dict(ev, start_at=self.NOW + timedelta(hours=5),
                      end_at=self.NOW + timedelta(hours=6))
        plugin.Plugin._auto_join_saving_sessions(stub, {"events": [pinned]}, self.NOW)
        self.assertIn("EVENT_90", stub.store["saving_sessions_not_our_region"])
        stub.store["saving_sessions_notified"] = []
        self._run(stub, [ev])
        self.assertEqual(stub.sent, [])
        self.assertEqual(stub.store["saving_sessions_upcoming"], [])

    def test_region_ids_parse_and_region_f_is_four(self):
        import octopus_api
        self.assertEqual(octopus_api._region_ids([{"regionId": 9}, {"regionId": 8}]), [8, 9])
        self.assertEqual(octopus_api._region_ids([]), [])
        self.assertIsNone(octopus_api._region_ids(None))
        self.assertEqual(octopus_api.GSP_REGION_IDS["F"], 4)
        # A letter never measured is unknown, never a guess from its place in
        # the alphabet: that guess (F = 6) hid nothing by luck and was wrong.
        self.assertNotIn("P", octopus_api.GSP_REGION_IDS)

    def test_the_real_refused_sessions_are_not_ours_and_the_joined_ones_are(self):
        """Region lists as Octopus sent them, 25-Nov-2026."""
        import octopus_api
        client = octopus_api.OctopusAPI.__new__(octopus_api.OctopusAPI)
        client.region = "F"
        ours = client.saving_session_region_id
        refused = {"EVENT_77": [8, 9, 10, 11, 12], "EVENT_86": [6, 7, 8, 9, 10, 12],
                   "EVENT_106": [6, 7, 8, 9, 10, 11, 12],
                   "EVENT_137": [5, 6, 7, 8, 9, 10, 11, 12],
                   "EVENT_152": [5, 6, 8, 9, 10, 12]}
        joined = {"EVENT_135": [4, 5, 6, 7, 8, 9, 10, 11, 12],
                  "EVENT_144": [3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
                  "EVENT_151": [4, 5, 6, 7, 8, 9, 10, 11, 12]}
        for code, regions in refused.items():
            self.assertNotIn(ours, regions, code)
        for code, regions in joined.items():
            self.assertIn(ours, regions, code)
        client.region = "P"
        self.assertIsNone(client.saving_session_region_id)


class TestAutoJoinSavingSessions(unittest.TestCase):

    TURN_DOWN  = "TURN_DOWN"
    TURN_UP    = "TURN_UP"
    HAPPY_HOUR = "WEEKEND_HAPPY_HOUR"

    # A FIXED clock, not datetime.now(). Since v5.107.0 the join consults the
    # Weekend Happy Hour deadline, so a suite anchored to the real calendar would
    # have begun failing by itself on 1 November 2026 — every event "in six hours"
    # past the scheme end, every join correctly refused, and nothing about it to do
    # with the code under test. Mid-September keeps the offsets meaning what they
    # have always meant. See [[feedback_test_fixtures_anchored_to_real_today]].
    NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)

    class _Stub:
        def __init__(self, prefs=None, store=None, result=None):
            self.pluginPrefs = prefs if prefs is not None else {}
            self.store       = store if store is not None else {}
            self.logger      = MagicMock()
            self.saved       = 0
            self.octopus     = MagicMock()
            self.octopus.join_saving_session_event.return_value = (
                result if result is not None else
                {"ok": True, "already": False, "permanent": False, "reason": "opted in"})

        def _save_accumulators(self):
            self.saved += 1

        _auto_join_saving_sessions  = plugin.Plugin._auto_join_saving_sessions
        _saving_session_for_us      = plugin.Plugin._saving_session_for_us
        # The REAL guard. Stubbing it would mean every test below ran without the
        # one check that decides whether the account gets committed.
        _happy_hour_token_verdict   = plugin.Plugin._happy_hour_token_verdict
        _session_join_verdict       = plugin.Plugin._session_join_verdict
        _session_inside_flux_peak   = plugin.Plugin._session_inside_flux_peak
        _flux_armed                 = plugin.Plugin._flux_armed
        _flux_enabled               = plugin.Plugin._flux_enabled
        _happy_hour_tokens_required = plugin.Plugin._happy_hour_tokens_required
        # staticmethod() required — see the note in TestCheckSavingSessions.
        happy_hour_slots_left       = staticmethod(plugin.Plugin.happy_hour_slots_left)

    def _event(self, direction="TURN_DOWN", joined=False, hours=6,
               code="E1", capacity=None):
        return {"id": "1", "code": code, "direction": direction, "joined": joined,
                "capacity": capacity, "reward_per_kwh_points": 76,
                "start_at": self.NOW + timedelta(hours=hours),
                "end_at":   self.NOW + timedelta(hours=hours + 1)}

    def _run(self, events, prefs=None, store=None, result=None, now=None):
        stub = self._Stub(prefs=prefs if prefs is not None else {"savingSessionAutoJoin": True},
                          store=store, result=result)
        stub._auto_join_saving_sessions({"events": events}, now or self.NOW)
        return stub

    # ---- the switch --------------------------------------------------
    def test_the_join_actually_consults_the_token_budget(self):
        """v5.107.0. The WIRING, not the arithmetic.

        A mutation replacing the whole guard call with `(True, "")` survived the
        budget tests untouched: they exercise the helper directly, and nothing
        asserted that the join ever asks it. Testing the logic is not testing the
        dispatched path.
        """
        ev = self._event()
        stub = self._run([ev],
                         prefs={"savingSessionAutoJoin": True,
                                "happyHourUsableHours": "2"},
                         store={"happy_hour_tokens": 4})   # two hours' worth already
        stub.octopus.join_saving_session_event.assert_not_called()
        self.assertFalse(ev.get("joined"))

    def test_a_refusal_on_budget_is_never_remembered_as_permanent(self):
        """It changes as tokens are spent and as the calendar moves.

        `saving_sessions_join_refused` is for Octopus saying no for good. Filing a
        budget refusal there would stop the session being reconsidered after he
        books an hour and frees the tokens up.
        """
        stub = self._run([self._event()],
                         prefs={"savingSessionAutoJoin": True,
                                "happyHourUsableHours": "2"},
                         store={"happy_hour_tokens": 4})
        self.assertEqual(stub.store.get("saving_sessions_join_refused", []), [])

    def test_a_session_still_joins_when_the_tokens_are_needed(self):
        ev = self._event()
        stub = self._run([ev],
                         prefs={"savingSessionAutoJoin": True,
                                "happyHourUsableHours": "4"},
                         store={"happy_hour_tokens": 4})   # wants 8, holds 4
        stub.octopus.join_saving_session_event.assert_called_once()
        self.assertTrue(ev.get("joined"))

    def test_off_by_default_joins_nothing(self):
        stub = self._run([self._event()], prefs={})
        stub.octopus.join_saving_session_event.assert_not_called()

    def test_the_string_false_is_off_not_on(self):
        # Indigo stores a saved checkbox as the STRING "false", and bare bool()
        # calls that True — which would opt the account in against the setting.
        stub = self._run([self._event()], prefs={"savingSessionAutoJoin": "false"})
        stub.octopus.join_saving_session_event.assert_not_called()

    def test_on_joins_an_announced_turn_down(self):
        stub = self._run([self._event()])
        stub.octopus.join_saving_session_event.assert_called_once_with("E1")

    # ---- which events may be joined ----------------------------------
    def test_never_joins_a_turn_up(self):
        # A Power Up wants MORE consumption. Opting in commits to something the
        # battery cannot help with.
        stub = self._run([self._event(direction=self.TURN_UP)])
        stub.octopus.join_saving_session_event.assert_not_called()

    def test_never_books_a_happy_hour(self):
        # Booking SPENDS a token, and the balance cannot be reconstructed from
        # the account history. That stays the owner's decision.
        stub = self._run([self._event(direction=self.HAPPY_HOUR)])
        stub.octopus.join_saving_session_event.assert_not_called()

    def test_never_joins_an_unknown_direction(self):
        for bad in ("UNKNOWN", "", None, "SOMETHING_NEW"):
            with self.subTest(direction=bad):
                stub = self._run([self._event(direction=bad)])
                stub.octopus.join_saving_session_event.assert_not_called()

    def test_does_not_rejoin_one_already_joined(self):
        stub = self._run([self._event(joined=True)])
        stub.octopus.join_saving_session_event.assert_not_called()

    def test_does_not_join_an_event_that_has_started(self):
        stub = self._run([self._event(hours=-1)])
        stub.octopus.join_saving_session_event.assert_not_called()

    def test_does_not_attempt_a_full_event(self):
        stub = self._run([self._event(capacity="FULL")])
        stub.octopus.join_saving_session_event.assert_not_called()
        # Review 06-12-2026, finding 79: full is how the session is now, not a
        # refusal for good. This asserted the fault itself, that a full session
        # went on the permanent list and was never tried again.
        self.assertNotIn("E1", stub.store.get("saving_sessions_join_refused") or [])

    # ---- what a result does to the state -----------------------------
    def test_success_marks_the_event_joined_in_place(self):
        # The alert and the manager's window cache are both built from this same
        # dict AFTER this runs. Without the write-through, a session we just
        # joined would be advertised as "NOT OPTED IN" and left un-armed.
        ev = self._event()
        self._run([ev])
        self.assertTrue(ev["joined"])

    def test_already_joined_result_also_marks_it_joined(self):
        ev = self._event()
        self._run([ev], result={"ok": True, "already": True,
                                "permanent": False, "reason": "already opted in"})
        self.assertTrue(ev["joined"])

    def test_permanent_refusal_is_remembered_and_not_retried(self):
        store = {}
        bad = {"ok": False, "already": False, "permanent": True, "reason": "not eligible"}
        stub = self._run([self._event()], store=store, result=bad)
        self.assertIn("E1", store["saving_sessions_join_refused"])
        self.assertEqual(stub.saved, 1)          # persisted, so a restart honours it
        # Second poll, same event: no further attempt.
        stub2 = self._run([self._event()], store=store, result=bad)
        stub2.octopus.join_saving_session_event.assert_not_called()

    def test_transient_failure_is_NOT_remembered_and_IS_retried(self):
        store = {}
        flaky = {"ok": False, "already": False, "permanent": False,
                 "reason": "network error"}
        self._run([self._event()], store=store, result=flaky)
        self.assertEqual(store.get("saving_sessions_join_refused", []), [])
        stub2 = self._run([self._event()], store=store, result=flaky)
        stub2.octopus.join_saving_session_event.assert_called_once_with("E1")

    def test_a_raising_api_does_not_kill_the_poll(self):
        stub = self._Stub(prefs={"savingSessionAutoJoin": True})
        stub.octopus.join_saving_session_event.side_effect = RuntimeError("boom")
        stub._auto_join_saving_sessions({"events": [self._event()]},
                                        datetime.now(timezone.utc))   # must not raise

    def test_no_octopus_client_is_silent_not_fatal(self):
        stub = self._Stub(prefs={"savingSessionAutoJoin": True})
        stub.octopus = None
        stub._auto_join_saving_sessions({"events": [self._event()]},
                                        datetime.now(timezone.utc))   # must not raise

    def test_nothing_persisted_when_nothing_changed(self):
        stub = self._run([self._event()])
        self.assertEqual(stub.saved, 0)   # a plain success writes no refusal


class TestAutoJoinOrdering(unittest.TestCase):
    """The opt-in must happen BEFORE the alert and BEFORE the window cache.

    Structural, from the parsed tree: both orderings are correctness, not style.
    Joining after the alert would push "NOT OPTED IN — join it in the Octopus app"
    for a session just joined; joining after the cache build would leave it
    un-armed until the next poll, which may be an hour and outlast the session.
    """

    def _body(self):
        import _plugin_source
        return _plugin_source.find_method("_check_saving_sessions")   # fails if not found

    def _line_of_call(self, fn, attr):
        for sub in ast.walk(fn):
            if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == attr):
                return sub.lineno
        return None

    def _line_of_assign_to(self, fn, key):
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Assign):
                for tgt in sub.targets:
                    if (isinstance(tgt, ast.Subscript)
                            and isinstance(tgt.slice, ast.Constant)
                            and tgt.slice.value == key):
                        return sub.lineno
        return None

    def test_auto_join_is_called_at_all(self):
        self.assertIsNotNone(
            self._line_of_call(self._body(), "_auto_join_saving_sessions"),
            "the poll no longer opts in")

    def test_auto_join_runs_before_the_pushover(self):
        fn   = self._body()
        join = self._line_of_call(fn, "_auto_join_saving_sessions")
        push = self._line_of_call(fn, "_send_pushover")
        self.assertIsNotNone(push, "the poll no longer alerts")
        self.assertLess(join, push)

    def test_auto_join_runs_before_the_window_cache_is_built(self):
        fn     = self._body()
        join   = self._line_of_call(fn, "_auto_join_saving_sessions")
        cache  = self._line_of_assign_to(fn, "saving_sessions_windows")
        self.assertIsNotNone(cache, "the window cache is no longer built here")
        self.assertLess(join, cache)


class TestPollAxleAccount(unittest.TestCase):
    """The wiring of the two-layer account read.

    Written because a mutation that removed the no-token guard survived the
    whole suite: every pure function underneath was covered and the method that
    calls them was not.
    """

    def _plugin(self, **prefs):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.pluginPrefs = dict({"axleEnabled": True, "axleReadAccount": True}, **prefs)
        p.store  = {}
        p.logger = MagicMock()
        p._merge_axle_payload   = MagicMock(return_value=0)
        p._check_unsettled_money = MagicMock()
        return p

    def test_does_nothing_at_all_when_the_pref_is_off(self):
        p = self._plugin(axleReadAccount=False)
        with patch.object(plugin._axle_account, "newest_live_token") as tok:
            p._poll_axle_account()
        tok.assert_not_called()
        p._merge_axle_payload.assert_not_called()

    def test_does_nothing_when_axle_itself_is_off(self):
        p = self._plugin(axleEnabled=False)
        with patch.object(plugin._axle_account, "newest_live_token") as tok:
            p._poll_axle_account()
        tok.assert_not_called()

    def test_NO_LIVE_TOKEN_MEANS_NO_FETCH_AND_A_NAMED_PROBLEM(self):
        """Without this guard the plugin calls the account with `None` as the
        bearer and reports whatever 401 comes back, which says nothing useful
        about the real cause."""
        p = self._plugin()
        with patch.object(plugin._axle_account, "newest_live_token", return_value=None), \
             patch.object(plugin._axle_account, "fetch_events") as fe:
            p._poll_axle_account()
        fe.assert_not_called()
        p._merge_axle_payload.assert_not_called()
        self.assertIn("sign-in link", p.store["axle_account_problem"])

    def test_a_missing_sign_in_link_is_recorded_but_not_logged(self):
        """Axle's emails have carried no link since October 2026, so this is
        known and permanent; it warned at every plugin start until 5.147.2."""
        p = self._plugin()
        with patch.object(plugin._axle_account, "newest_live_token", return_value=None), \
             patch.object(plugin, "vpp_log") as vl:
            p._poll_axle_account()
        vl.assert_not_called()

    def test_the_flux_resting_line_is_not_logged_but_a_real_plan_is(self):
        """5.147.3: "outside the Flux windows" is the state about 19 hours a
        day and was logged after every window and every start."""
        fs = plugin._flux_strategy
        p = self._plugin()
        rest = fs.FluxDecision(mode=fs.MODE_SOLAR, owns=False,
                               decision_at=datetime.now(timezone.utc),
                               reason=fs.OUTSIDE_WINDOWS_REASON)
        real = fs.FluxDecision(mode=fs.MODE_SOLAR, owns=False,
                               decision_at=datetime.now(timezone.utc),
                               reason="peak window, but the roof is still generating")
        with patch.object(plugin, "log") as lg:
            p._flux_log_decision(rest)
            lg.assert_not_called()
            p._flux_log_decision(real)
            self.assertEqual(lg.call_count, 1)
            p._flux_log_decision(rest)
            self.assertEqual(lg.call_count, 1)

    def test_two_flux_notes_that_take_turns_are_logged_once_each(self):
        """5.154.1: 17 lines in seven minutes on 22-Dec-2026, from one clause coming and
        going. The rule itself is flux_strategy.note_to_log(); this is that it is used, and
        that what it returns is kept for the next tick."""
        fs = plugin._flux_strategy
        def charge(tail):
            return fs.FluxDecision(mode=fs.MODE_CHARGE, owns=True, ems_mode=3,
                                   decision_at=datetime.now(timezone.utc),
                                   charge_limit_w=9000, discharge_limit_w=0,
                                   charge_cutoff_pct=100.0, discharge_cutoff_pct=20.0,
                                   reason="buying about 19.6 kWh" + tail)
        p = self._plugin()
        with patch.object(plugin, "log") as lg:
            for _ in range(8):
                p._flux_log_decision(charge(""))
                p._flux_log_decision(charge(". About 0.5 kWh of it cannot be bought"))
            self.assertEqual(lg.call_count, 2)
            sale = fs.FluxDecision(mode=fs.MODE_EXPORT, owns=True, ems_mode=5,
                                   decision_at=datetime.now(timezone.utc),
                                   charge_limit_w=0, discharge_limit_w=9000,
                                   charge_cutoff_pct=100.0, discharge_cutoff_pct=20.0,
                                   reason="selling")
            p._flux_log_decision(sale)
            p._flux_log_decision(charge(""))
            self.assertEqual(lg.call_count, 4, "a change in what the inverter does always speaks")
            p._flux_log_decision(charge(". About 0.5 kWh of it cannot be bought"))
            p._flux_log_decision(charge(""))
            self.assertEqual(lg.call_count, 5)
            with patch.object(plugin.time, "time", return_value=time.time() + fs.NOTE_STALE_S + 60):
                p._flux_log_decision(charge(""))
            self.assertEqual(lg.call_count, 6, "back for good, by the real clock, it is logged again")
            rest = fs.FluxDecision(mode=fs.MODE_SOLAR, owns=False,
                                   decision_at=datetime.now(timezone.utc),
                                   reason=fs.OUTSIDE_WINDOWS_REASON)
            p._flux_log_decision(rest)
            p._flux_log_decision(charge(""))
            self.assertEqual(lg.call_count, 7, "the next night's plan is news, though the words are the same")

    def test_the_resting_state_forgets_what_was_logged_before_it(self):
        """One of the peak window's notes asks the same of the inverter as the resting state,
        nothing, so it is the resting state that parts one evening's from the next's."""
        fs = plugin._flux_strategy
        def solar(reason):
            return fs.FluxDecision(mode=fs.MODE_SOLAR, owns=False,
                                   decision_at=datetime.now(timezone.utc), reason=reason)
        rest, banks = solar(fs.OUTSIDE_WINDOWS_REASON), solar("peak window, but the roof is still generating")
        self.assertEqual(fs.note_spell(rest), fs.note_spell(banks), "or this test shows nothing")
        p = self._plugin()
        with patch.object(plugin, "log") as lg:
            for d in (rest, banks, banks, rest, banks):
                p._flux_log_decision(d)
        self.assertEqual(lg.call_count, 2)

    def test_the_decision_audit_is_logged_only_with_debug_on(self):
        """5.147.4: the audit was eleven Event Log lines at every change of
        action; the one-line reason stays."""
        from types import SimpleNamespace
        d = SimpleNamespace(action="self_consumption", reason="24h sufficient",
                            audit_trail=[("CONTEXT", "SOC 86%"), ("DEFAULT", "matched")])
        snap = SimpleNamespace(pv_watts=0)
        for debug, lines in ((False, 1), (True, 5)):
            p = self._plugin()
            p.debug = debug
            with patch.object(plugin, "log") as lg:
                p._log_manager_decision(d, snap, 86.0)
            self.assertEqual(lg.call_count, lines, f"debug={debug}")
            self.assertIn("24h sufficient", lg.call_args_list[0][0][0])

    def test_a_flux_deferral_before_the_first_price_read_is_not_logged(self):
        """5.147.5: the supervisor steps about 30 s before the first Octopus
        read after a restart and said "no Flux import prices at all"."""
        fs = plugin._flux_strategy
        d = fs.FluxDecision(mode=fs.MODE_DEFER, owns=False,
                            decision_at=datetime.now(timezone.utc),
                            reason="no Flux decision — no prices")
        p = self._plugin()
        with patch.object(plugin, "log") as lg:
            p._flux_log_decision(d)
            lg.assert_not_called()
            self.assertTrue(p._flux_waiting_for_first_prices(d))
            # It outlasts the wait: it speaks.
            p.store["flux_first_step_at"] -= plugin.FLUX_STARTUP_QUIET_S + 1
            p._flux_log_decision(d)
            self.assertEqual(lg.call_count, 1)
        # A read that failed, or one that worked, ends the wait at once.
        for key, val in (("flux_rates_problem", "HTTP 500"), ("flux_rates_at", 1.0)):
            p = self._plugin()
            p.store[key] = val
            with patch.object(plugin, "log") as lg:
                p._flux_log_decision(d)
            self.assertEqual(lg.call_count, 1, key)

    def test_a_read_that_fails_still_warns(self):
        p = self._plugin()
        with patch.object(plugin._axle_account, "newest_live_token",
                          return_value=("tok", datetime.now(timezone.utc), "site")), \
             patch.object(plugin._axle_account, "fetch_events",
                          return_value={"events": None, "note": "HTTP 403"}), \
             patch.object(plugin, "vpp_log") as vl:
            p._poll_axle_account()
        self.assertEqual(vl.call_count, 1)
        self.assertIn("403", vl.call_args[0][0])

    def test_a_failing_events_feed_stops_before_the_money(self):
        p = self._plugin()
        with patch.object(plugin._axle_account, "newest_live_token",
                          return_value=("tok", datetime.now(timezone.utc), "site")), \
             patch.object(plugin._axle_account, "fetch_events",
                          return_value={"events": None, "note": "HTTP 403"}), \
             patch.object(plugin._axle_account, "fetch_account") as fa:
            p._poll_axle_account()
        fa.assert_not_called()
        self.assertIn("403", p.store["axle_account_problem"])

    def test_THE_EVENT_LIST_LANDS_EVEN_WHEN_THE_MONEY_FETCH_FAILS(self):
        """The whole reason for two layers. If the account payload's encoding
        moves, the ledger must still learn which events Axle consider settled,
        so the failure is loud rather than silent."""
        p = self._plugin()
        events = [{"start_time": "2026-09-07T18:00:00+00:00",
                   "end_time": "2026-09-07T19:00:00+00:00",
                   "settled_via": "boundary_meter"}]
        with patch.object(plugin._axle_account, "newest_live_token",
                          return_value=("tok", datetime.now(timezone.utc), "site")), \
             patch.object(plugin._axle_account, "fetch_events",
                          return_value={"events": events, "note": ""}), \
             patch.object(plugin._axle_account, "fetch_account",
                          return_value={"payload": None, "note": "could not be decoded"}):
            p._poll_axle_account()

        p._merge_axle_payload.assert_called_once_with({"events": events})
        self.assertEqual(p.store["axle_account_problem"], "")
        self.assertIn("decoded", p.store["axle_money_problem"])
        p._check_unsettled_money.assert_called_once()

    def test_both_layers_landing_clears_both_problems(self):
        p = self._plugin()
        payload = {"balance": {}, "transactions": []}
        with patch.object(plugin._axle_account, "newest_live_token",
                          return_value=("tok", datetime.now(timezone.utc), "site")), \
             patch.object(plugin._axle_account, "fetch_events",
                          return_value={"events": [], "note": ""}), \
             patch.object(plugin._axle_account, "fetch_account",
                          return_value={"payload": payload, "note": ""}):
            p._poll_axle_account()

        self.assertEqual(p._merge_axle_payload.call_count, 2)
        self.assertEqual(p.store["axle_account_problem"], "")
        self.assertEqual(p.store["axle_money_problem"], "")

    def test_a_broken_unsettled_check_cannot_take_the_tick_down(self):
        p = self._plugin()
        p._check_unsettled_money = MagicMock(side_effect=RuntimeError("boom"))
        with patch.object(plugin._axle_account, "newest_live_token",
                          return_value=("tok", datetime.now(timezone.utc), "site")), \
             patch.object(plugin._axle_account, "fetch_events",
                          return_value={"events": [], "note": ""}), \
             patch.object(plugin._axle_account, "fetch_account",
                          return_value={"payload": None, "note": "x"}):
            p._poll_axle_account()      # must not raise


class TestSettlementEmailRefusalIsQuietWhenAlreadySettled(unittest.TestCase):
    """42 identical warnings in the week to 12-Sep-2026, every six hours, about
    the 21-May event — whose authentic figure (0.036 kWh, 4p) Axle's own account
    had already supplied. "Enter it by hand" was not noise, it was wrong."""

    WINDOW = ("2026-05-21T19:30:00+00:00", "2026-05-21T20:30:00+00:00")
    NOTE   = "Axle settled 0.04 kWh but their low-export template states no amount"

    _NO_WINDOW = object()   # `window=None` must be expressible; a bare None default
                            # fell through to WINDOW and the no-window case could
                            # never actually be tested.

    def _plugin(self, refusal=True, window=_NO_WINDOW):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store  = {}
        p.logger = MagicMock()
        p._window_for_event_date = MagicMock(return_value=None)
        p._merge_axle_payload    = MagicMock(return_value=1)
        p._ledger_has_figure_for = MagicMock(return_value=False)
        p._parsed = {"payload": None, "note": self.NOTE,
                     "window": self.WINDOW if window is self._NO_WINDOW else window}
        if not refusal:
            p._parsed = {"payload": {"transactions": [{
                "start_time": "2026-05-21T19:30:00+00:00",
                "flex_kwh": -0.036, "credit_pence": 4}]},
                "note": "", "window": self.WINDOW}
        return p

    def _run(self, p):
        with patch.object(plugin._axle_email, "parse_settlement_email",
                          return_value=p._parsed), \
             patch.object(plugin, "vpp_log") as vlog:
            p._ingest_settlement_email("a@axle.energy", "results are in", "b", None)
        return vlog

    def test_SILENT_WHEN_THE_LEDGER_ALREADY_HOLDS_THE_FIGURE(self):
        p = self._plugin()
        p._ledger_has_figure_for = MagicMock(return_value=True)
        vlog = self._run(p)
        vlog.assert_not_called()
        p.logger.debug.assert_called()

    def test_warns_once_when_the_figure_really_is_missing(self):
        p = self._plugin()
        vlog = self._run(p)
        self.assertEqual(vlog.call_count, 1)
        self.assertEqual(vlog.call_args[0][1], "WARNING")
        self.assertIn("by hand", vlog.call_args[0][0])

    def test_AND_STAYS_QUIET_ON_EVERY_LATER_SCAN(self):
        """The mail scan re-reads the same message every six hours by design."""
        p = self._plugin()
        first = self._run(p)
        self.assertEqual(first.call_count, 1)
        for _ in range(4):
            again = self._run(p)
            self.assertEqual(again.call_count, 0)

    def test_a_successful_import_clears_the_latch(self):
        p = self._plugin()
        self._run(p)
        self.assertIn(self.WINDOW[0], p.store["vpp_email_refusal_seen"])
        p._parsed = self._plugin(refusal=False)._parsed
        self._run(p)
        self.assertNotIn(self.WINDOW[0], p.store["vpp_email_refusal_seen"])

    def test_a_refusal_with_no_window_still_warns_but_offers_no_hand_entry(self):
        """Nothing to hand-enter against if we cannot say which event it was."""
        p = self._plugin(window=None)
        vlog = self._run(p)
        self.assertEqual(vlog.call_count, 1)
        self.assertNotIn("by hand", vlog.call_args[0][0])

    def test_an_unrelated_message_never_warns(self):
        p = self._plugin()
        p._parsed = {"payload": None, "note": "not an Axle settlement email",
                     "window": None}
        vlog = self._run(p)
        vlog.assert_not_called()


class TestLedgerHasFigureFor(unittest.TestCase):

    def _plugin(self, ledger):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p._vpp_ledger_path = MagicMock(return_value="/nowhere/vpp_ledger.json")
        p._ledger = ledger
        return p

    def _ask(self, p, start):
        with patch.object(plugin._vpp_ledger, "load_ledger", return_value=p._ledger):
            return p._ledger_has_figure_for(start)

    def _led(self, txs):
        return {"axle": {"transactions": txs}}

    def test_true_for_a_settled_window(self):
        p = self._plugin(self._led([{"transaction_type": "flex event",
                                     "start_time": "2026-05-21T19:30:00+00:00",
                                     "credit_pence": 4}]))
        self.assertTrue(self._ask(p, "2026-05-21T19:30:00+00:00"))

    def test_A_GENUINE_ZERO_STILL_COUNTS_AS_A_FIGURE(self):
        """Axle record a nil event as a real 0p transaction. Treating it as
        missing would nag for ever about an event that settled correctly."""
        p = self._plugin(self._led([{"transaction_type": "flex event",
                                     "start_time": "2026-04-20T07:00:00+00:00",
                                     "credit_pence": 0}]))
        self.assertTrue(self._ask(p, "2026-04-20T07:00:00+00:00"))

    def test_false_for_a_different_window(self):
        p = self._plugin(self._led([{"transaction_type": "flex event",
                                     "start_time": "2026-05-21T19:30:00+00:00",
                                     "credit_pence": 4}]))
        self.assertFalse(self._ask(p, "2026-09-11T17:00:00+00:00"))

    def test_a_top_up_is_not_an_event_figure(self):
        p = self._plugin(self._led([{"transaction_type": "flex period top-up",
                                     "start_time": "2026-05-21T19:30:00+00:00",
                                     "credit_pence": 806}]))
        self.assertFalse(self._ask(p, "2026-05-21T19:30:00+00:00"))

    def test_AN_UNREADABLE_LEDGER_IS_NOT_ALREADY_HELD(self):
        """Unknown must never be read as 'nothing to do' — that would silence
        the warning for the one case where it matters most.

        The rows below WOULD match. An empty list cannot test this: it returns
        False whether the load_error guard is there or not, so the assertion
        passes for the wrong reason — a mutation removing the guard survived
        exactly that fixture."""
        p = self._plugin({"load_error": "boom",
                          "axle": {"transactions": [
                              {"transaction_type": "flex event",
                               "start_time": "2026-05-21T19:30:00+00:00",
                               "credit_pence": 4}]}})
        self.assertFalse(self._ask(p, "2026-05-21T19:30:00+00:00"))

    def test_no_start_is_false(self):
        p = self._plugin(self._led([]))
        self.assertFalse(self._ask(p, None))

    def test_rubbish_rows_do_not_raise(self):
        p = self._plugin(self._led([None, 7, "x", {}]))
        self.assertFalse(self._ask(p, "2026-05-21T19:30:00+00:00"))


class TestWarnOnceLatchesSurviveARestart(unittest.TestCase):
    """An in-memory warn-once latch is a warn-once-PER-RESTART latch.

    Measured 12-Sep-2026: the settlement-divergence warning had fired 18 times
    over 6 days, every one about the SAME 11-Aug event — a fault already found
    and fixed in v5.61.1, about a window a month old that nobody could now act
    on. `self.store["settlement_warned"] = set()` runs at every start, so the
    latch was reset by every reload. A warning that cannot be cleared only
    teaches the reader to skim warnings.
    """

    LATCHES = ("settlement_warned", "vpp_settled_unpaid_seen", "vpp_email_refusal_seen")

    # The saver reads these directly with store[...], so a bare dict raises
    # KeyError before it ever reaches the latches. Listed explicitly rather than
    # defaulted, so a new mandatory key fails this fixture loudly instead of
    # quietly changing what the test covers.
    _REQUIRED = {"pv_daily_kwh": 0.0, "grid_import_daily_kwh": 0.0,
                 "grid_export_daily_kwh": 0.0, "home_daily_kwh": 0.0,
                 "peak_soc": 0.0, "min_soc": 100.0, "today_date": "2026-09-12",
                 "pv_lifetime_start_kwh": 0.0, "import_lifetime_start_kwh": 0.0,
                 "export_lifetime_start_kwh": 0.0, "power_cut_started_at": None}

    def _plugin(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store   = dict(self._REQUIRED)
        p.logger  = MagicMock()
        p.pluginPrefs = {}
        p.daily_energy = None
        p._state_lock = threading.RLock()
        # Collaborators the saver/loader call on the way past. Mocked so this
        # test is about the LATCHES and fails only when they break.
        p._save_home_profile = MagicMock()
        p._load_home_profile = MagicMock()
        p._get_data_dir      = lambda: p.data_dir
        return p

    def test_all_three_latches_are_written_to_the_accumulator_file(self):
        p = self._plugin()
        for k in self.LATCHES:
            p.store[k] = {f"2026-08-11T19:{i:02d}" for i in range(3)}
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "accumulators.json")
            p.data_dir = td
            p._save_accumulators_locked(path)
            import json as _json
            data = _json.load(open(path, encoding="utf-8"))
        for k in self.LATCHES:
            self.assertIn(k, data, f"{k} is not persisted")
            self.assertEqual(len(data[k]), 3)
            self.assertIsInstance(data[k], list, "a set is not JSON-serialisable")

    def test_THEY_COME_BACK_AS_SETS_AFTER_A_RESTART(self):
        """The three checks that read them do `key in latch` and `.add()`, so a
        list would work for the first and silently break the second."""
        p = self._plugin()
        for k in self.LATCHES:
            p.store[k] = {"2026-08-11T19:30"}
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "accumulators.json")
            p.data_dir = td
            p._save_accumulators_locked(path)

            fresh = self._plugin()
            fresh.data_dir = td
            for k in self.LATCHES:
                fresh.store[k] = set()          # what __init__ does at every start
            fresh._load_accumulators()

        for k in self.LATCHES:
            self.assertIsInstance(fresh.store[k], set, f"{k} came back as a list")
            self.assertIn("2026-08-11T19:30", fresh.store[k],
                          f"{k} lost its entry across the restart")

    def test_an_absent_file_leaves_the_latches_empty_rather_than_raising(self):
        p = self._plugin()
        with tempfile.TemporaryDirectory() as td:
            p.data_dir = td
            for k in self.LATCHES:
                p.store[k] = set()
            p._load_accumulators()             # no file at all
        for k in self.LATCHES:
            self.assertEqual(p.store[k], set())



# ======================================================================
# octopus_sessions.upcoming — the DISPLAY list (15-Sep-2026)
# ======================================================================
# `windows` is what the manager drives from, so it is filtered to JOINED
# turn-downs and happy hours. That makes it unusable for telling a human a
# session exists and has not been opted into — the session is simply absent,
# and absence reads as all-clear. `upcoming` is the unfiltered companion.

class TestUpcomingSessionsForDisplay(unittest.TestCase):

    class _Stub:
        def __init__(self, octopus_data, store=None, prefs=None):
            self.octopus = MagicMock()
            self.octopus.get_saving_sessions.return_value = octopus_data
            self.store       = store if store is not None else {"saving_sessions_notified": []}
            self.pluginPrefs = prefs if prefs is not None else {}
            self.logger      = MagicMock()
            self.sent        = []
            self.saved       = 0

        def _send_pushover(self, title, body, priority="0"):
            self.sent.append((title, body, priority))
            return True     # as the real one does when the message went (5.150.22)

        def _save_accumulators(self):
            self.saved += 1

        _auto_join_saving_sessions = plugin.Plugin._auto_join_saving_sessions
        _saving_session_for_us = plugin.Plugin._saving_session_for_us
        # v5.112.x: the poll's Happy Hour steps, real and inert with their
        # checkboxes absent — so these tests run the path production runs
        # rather than falling into its error guard.
        _apply_local_happy_hour_bookings = plugin.Plugin._apply_local_happy_hour_bookings
        _auto_book_happy_hours    = plugin.Plugin._auto_book_happy_hours
        _happy_hour_morning_note  = plugin.Plugin._happy_hour_morning_note

        # v5.116.0: the history trim is real; claim recording is captured, not run,
        # because it writes a file the stub has no folder for.
        _recent_session_history = plugin.Plugin._recent_session_history

        def _record_free_hour_claims(self, events):
            self.free_hour_events = list(events)
        _happy_hour_slots_by_day  = plugin.Plugin._happy_hour_slots_by_day

    def _event(self, direction="TURN_DOWN", joined=True, hours=6, event_id="1",
               points=72, capacity=None):
        start = datetime.now(timezone.utc) + timedelta(hours=hours)
        return {"id": event_id, "code": f"E{event_id}", "direction": direction,
                "joined": joined, "capacity": capacity,
                "reward_per_kwh_points": points,
                "start_at": start, "end_at": start + timedelta(hours=1)}

    def _run(self, events):
        # Mark every event as already announced so the alert loop skips it. These
        # tests are about the CACHE the page reads, and the alert path has its own
        # class above — entangling the two would make a Happy Hour test fail over
        # the wording of a Pushover.
        store = {"saving_sessions_notified": [str(e["id"]) for e in events]}
        stub = self._Stub({"has_joined": True, "events": events}, store=store)
        plugin.Plugin._check_saving_sessions(stub)
        return stub

    def _ids(self, stub, key):
        return [str(w.get("id")) for w in (stub.store.get(key) or [])]

    # ---- the whole point of the list ---------------------------------
    def test_an_unjoined_session_is_in_upcoming_but_not_in_windows(self):
        stub = self._run([self._event(joined=False)])
        self.assertIn("1", self._ids(stub, "saving_sessions_upcoming"))
        self.assertNotIn("1", self._ids(stub, "saving_sessions_windows"))

    def test_a_turn_up_is_in_upcoming_but_not_in_windows(self):
        stub = self._run([self._event(direction="TURN_UP")])
        self.assertIn("1", self._ids(stub, "saving_sessions_upcoming"))
        self.assertNotIn("1", self._ids(stub, "saving_sessions_windows"))

    def test_a_joined_turn_down_is_in_both(self):
        stub = self._run([self._event()])
        self.assertIn("1", self._ids(stub, "saving_sessions_upcoming"))
        self.assertIn("1", self._ids(stub, "saving_sessions_windows"))

    # ---- what each entry carries -------------------------------------
    def test_the_joined_flag_is_carried_and_is_a_real_bool(self):
        for joined in (True, False):
            with self.subTest(joined=joined):
                stub = self._run([self._event(joined=joined)])
                row = stub.store["saving_sessions_upcoming"][0]
                self.assertIs(row["joined"], joined)

    def test_direction_points_and_capacity_are_carried(self):
        stub = self._run([self._event(direction="WEEKEND_HAPPY_HOUR",
                                      points=0, capacity="FULL")])
        row = stub.store["saving_sessions_upcoming"][0]
        self.assertEqual(row["direction"], "WEEKEND_HAPPY_HOUR")
        self.assertEqual(row["capacity"], "FULL")
        self.assertEqual(row["points"], 0)

    def test_start_and_end_are_iso_strings_a_browser_can_parse(self):
        stub = self._run([self._event()])
        row = stub.store["saving_sessions_upcoming"][0]
        for key in ("start", "end"):
            self.assertIsInstance(row[key], str)
            # Must survive a round trip, or the page renders "Invalid Date".
            self.assertIsNotNone(datetime.fromisoformat(row[key]).tzinfo)

    # ---- what must NOT be in it --------------------------------------
    def test_a_finished_session_is_dropped(self):
        stub = self._run([self._event(hours=-6)])
        self.assertEqual(stub.store["saving_sessions_upcoming"], [])

    def test_a_live_session_is_kept(self):
        # Started half an hour ago, ends in half an hour. This is the case the
        # banner most needs, so an end-based filter is required — a start-based
        # one would drop it the moment it began.
        stub = self._run([self._event(hours=-0.5)])
        self.assertEqual(len(stub.store["saving_sessions_upcoming"]), 1)

    def test_a_session_beyond_the_horizon_is_dropped(self):
        stub = self._run([self._event(hours=24 * 30)])
        self.assertEqual(stub.store["saving_sessions_upcoming"], [])

    def test_a_happy_hour_a_few_days_out_still_shows(self):
        # The manager's horizon is 2 days; this list runs to 8 so a weekend slot
        # is visible when it is announced rather than on the morning.
        stub = self._run([self._event(direction="WEEKEND_HAPPY_HOUR", hours=24 * 4)])
        self.assertEqual(len(stub.store["saving_sessions_upcoming"]), 1)

    def test_no_events_gives_an_empty_list_not_a_missing_key(self):
        stub = self._run([])
        self.assertEqual(stub.store["saving_sessions_upcoming"], [])


class TestPreChargeNeverStopsARunningExport(unittest.TestCase):
    """21-Sep-2026 18:01:32 live: the pre-charge "stop charging" step wrote Self
    Consumption over a Saving Session export (mode 0x05), because it only knew
    Axle's old ESS-first 0x06. Verify put the export back 37 s later."""

    def _p(self, mode, **store):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.modbus = MagicMock()
        p.modbus.read_ems_mode.return_value = mode
        p.store  = {"vpp_state": plugin.VPP_PRE_CHARGING, "vpp_pre_charge_soc": 60.0,
                    "vpp_charge_stopped": False, "grid_export_daily_kwh": 0.0,
                    "export_active": False, "saving_session_export_active": False}
        p.store.update(store)
        p.latest_inverter_data = {"batterySoc": 86.7}
        for name in ("_vpp_transition", "_trigger_event", "_write_vpp_event_header",
                     "_update_vpp_device", "_start_vpp_precharge", "_end_vpp_export",
                     "_log_vpp_snapshot", "_set_vpp_discharge_cutoff",
                     "_restore_discharge_cutoff"):
            setattr(p, name, MagicMock())
        p._event_is_daytime = MagicMock(return_value=True)
        start = datetime.now(timezone.utc) + timedelta(minutes=28)
        self.event = {"start_time": start, "end_time": start + timedelta(hours=1),
                      "import_export": "export", "duration_hrs": 1.0}
        return p

    def test_pv_first_export_is_left_alone(self):
        p = self._p(0x05)
        p._apply_vpp_event(self.event)
        p.modbus.set_self_consumption.assert_not_called()

    def test_ess_first_export_is_left_alone(self):
        p = self._p(0x06)
        p._apply_vpp_event(self.event)
        p.modbus.set_self_consumption.assert_not_called()

    def test_a_pre_charge_sharing_with_the_flux_sale_writes_nothing(self):
        """5.127.1: the sale may have sold out and handed back, so the mode reads
        Self Consumption here, but the pre-charge still owns nothing."""
        p = self._p(0x02, vpp_floor_deferred=True)
        p._apply_vpp_event(self.event)
        p.modbus.set_self_consumption.assert_not_called()

    def test_a_session_export_flag_protects_it_when_the_read_fails(self):
        p = self._p(None, saving_session_export_active=True)
        p._apply_vpp_event(self.event)
        p.modbus.set_self_consumption.assert_not_called()

    def test_nothing_is_written_when_nothing_is_exporting_either(self):
        """5.131.0: the "stop charging" step is gone — pre-charge charges nothing,
        so it had nothing to stop. The inverter is left as it is until T-2min."""
        p = self._p(0x02)
        p._apply_vpp_event(self.event)
        p.modbus.set_self_consumption.assert_not_called()
        p.modbus.set_remote_ems_mode.assert_not_called()



class TestHappyHourImportRunsToTheEndOfTheWindow(unittest.TestCase):
    """v5.112.0. The free hour used to stop in software at the target and hand
    back to self consumption, which put the house on the battery for the rest of
    the free hour. Now the hardware cutoff stops the charging AT the target, the
    battery's discharge is pinned at zero, and only the window end (or the
    overrun backstop) hands back."""

    def _mk(self, soc=60.0, active=False, target_now=0.0):
        from battery_manager import Decision
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        m = p.modbus  = MagicMock()
        m.connected   = True
        m.force_charge.return_value      = True
        m.set_charge_cutoff.return_value = True
        p.latest_inverter_data = {"batterySoc": soc}
        p.store = {
            "import_active":            active,
            "export_active":            False,
            "happy_hour_import_active": active,
            "happy_hour_anchor_kwh":    2.0 if active else None,
            "grid_import_daily_kwh":    3.0,
            "import_target_soc":        target_now,
            "import_scheduled_time":    None,
        }
        p._set_import_cutoff  = MagicMock()
        p._save_accumulators  = MagicMock()
        p._trigger_event      = MagicMock()
        return p, Decision

    def _hh(self, Decision, target):
        return Decision(action=plugin.ACTION_HAPPY_HOUR_IMPORT, reason="free hour",
                        target_soc_pct=target, power_watts=10000)

    def test_the_hardware_cutoff_is_the_target_itself(self):
        p, Decision = self._mk()
        p._act_on_decision(self._hh(Decision, 95.0))
        self.assertEqual(p.modbus.force_charge.call_args.kwargs["cutoff_soc"], 95.0)
        self.assertTrue(p.store["happy_hour_import_active"])
        self.assertEqual(p.store["happy_hour_anchor_kwh"], 3.0)

    def test_the_battery_does_not_run_the_house_during_the_free_hour(self):
        p, Decision = self._mk()
        p._act_on_decision(self._hh(Decision, 100.0))
        p.modbus.set_discharge_limit.assert_called_once_with(0)

    def test_reaching_the_target_does_not_hand_back_while_the_hour_runs(self):
        """The end-of-method 'import target reached' check used to end EVERY
        import at its target, this one included."""
        p, Decision = self._mk(soc=100.0, active=True, target_now=100.0)
        p._act_on_decision(self._hh(Decision, 100.0))
        p.modbus.set_self_consumption.assert_not_called()
        self.assertTrue(p.store["import_active"])
        self.assertTrue(p.store["happy_hour_import_active"])

    def test_an_ordinary_import_still_stops_at_its_target(self):
        """The exemption is the free hour's alone."""
        from battery_manager import Decision
        p, _ = self._mk(soc=90.0)
        p.store["import_active"]     = True
        p.store["import_target_soc"] = 85.0
        p._act_on_decision(Decision(action=plugin.ACTION_SCHEDULE_IMPORT, reason="x"))
        p.modbus.set_self_consumption.assert_called()
        self.assertFalse(p.store["import_active"])

    def test_a_rising_target_moves_the_hardware_stop(self):
        """95 -> 100 when the afternoon passes the clip test."""
        p, Decision = self._mk(soc=94.0, active=True, target_now=95.0)
        p._act_on_decision(self._hh(Decision, 100.0))
        p.modbus.set_charge_cutoff.assert_called_once_with(100.0)
        self.assertEqual(p.store["import_target_soc"], 100.0)
        p.modbus.force_charge.assert_not_called()

    def test_an_unchanged_target_writes_nothing(self):
        p, Decision = self._mk(soc=80.0, active=True, target_now=100.0)
        p._act_on_decision(self._hh(Decision, 100.0))
        p.modbus.set_charge_cutoff.assert_not_called()
        p.modbus.force_charge.assert_not_called()


class TestVerifyHoldsTheFreeHourDischargeAtZero(unittest.TestCase):
    """The verify pass must hold the zero discharge limit of a free hour, not
    'correct' it back to the inverter maximum inside a minute."""

    def _mk(self, discharge_w, happy=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.pluginPrefs = {"inverterMaxKw": "10.0", "batteryHealthCutoff": "1.0"}
        p.store = {
            "vpp_state": plugin.VPP_IDLE,
            "saving_session_export_active": False,
            "export_active": False,
            "solar_overflow_active": False,
            "vpp_cutoff_raised": False,
            "flood_prev_target_soc": None,
            "import_charge_cutoff_pct": 100.0 if happy else None,
            "import_active": True,
            "happy_hour_import_active": happy,
        }
        m = p.modbus = MagicMock()
        m.connected = True
        m.read_ems_mode.return_value         = 0x03
        m.read_discharge_limit.return_value  = discharge_w
        m.read_charge_limit.return_value     = 10000
        m.read_discharge_cutoff.return_value = 1.0
        m.read_charge_cutoff.return_value    = 100.0
        return p

    def test_a_zero_discharge_limit_is_left_alone_in_a_free_hour(self):
        p = self._mk(discharge_w=0)
        p._verify_ems_registers()
        p.modbus.set_discharge_limit.assert_not_called()

    def test_a_drifted_limit_is_put_back_to_zero_in_a_free_hour(self):
        p = self._mk(discharge_w=10000)
        p._verify_ems_registers()
        p.modbus.set_discharge_limit.assert_called_once_with(0)

    def test_an_ordinary_import_still_expects_the_maximum(self):
        p = self._mk(discharge_w=0, happy=False)
        p._verify_ems_registers()
        p.modbus.set_discharge_limit.assert_called_once_with(10000)



class TestSavingSessionEndHandsBackOnce(unittest.TestCase):
    """10-Sep and 16-Sep-2026 live: at the end of a Saving Session the manager ran
    the whole hand-back twice in nine seconds, "Saving Session export ended" and
    then "Export disabled". The session block handed back, and the generic
    export-end branch did it again because _drive_vpp_export had also set
    export_active. One hand-back per tick; the retry path must survive."""

    def _mk(self, confirmed=True, flood_target=None):
        from battery_manager import Decision
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        m = p.modbus  = MagicMock()
        m.connected   = True
        m.set_self_consumption.return_value = confirmed
        p.latest_inverter_data = {"batterySoc": 66.0, "emsWorkMode": "Discharge PV First"}
        p.store = {
            "import_active":                False,
            "export_active":                True,
            "saving_session_export_active": True,
            "happy_hour_import_active":     False,
            "solar_overflow_active":        False,
            "flood_prev_target_soc":        flood_target,
            "import_target_soc":            0.0,
            "import_scheduled_time":        None,
            "vpp_handback_pending":         False,
        }
        p._trigger_event          = MagicMock()
        p._set_flood_prev_target  = MagicMock()
        p._write_policy_floors    = MagicMock(return_value=1.0)
        decision = Decision(action=plugin.ACTION_SELF_CONSUMPTION, reason="window over")
        return p, decision

    def test_one_hand_back_when_both_flags_are_set(self):
        p, d = self._mk()
        p._act_on_decision(d)
        self.assertEqual(p.modbus.set_self_consumption.call_count, 1)
        self.assertFalse(p.store["saving_session_export_active"])
        self.assertFalse(p.store["export_active"])
        self.assertFalse(p.store["vpp_handback_pending"])

    def test_an_unconfirmed_hand_back_still_queues_the_retry(self):
        """The retry refuses to run while export_active is True, so the flag must
        still clear on the tick whose hand-back failed."""
        p, d = self._mk(confirmed=False)
        p._act_on_decision(d)
        self.assertEqual(p.modbus.set_self_consumption.call_count, 1)
        self.assertTrue(p.store["vpp_handback_pending"])
        self.assertFalse(p.store["export_active"])

    def test_an_ordinary_export_end_still_hands_back(self):
        """Control: with no session running the generic branch does its job."""
        p, d = self._mk()
        p.store["saving_session_export_active"] = False
        p._act_on_decision(d)
        self.assertEqual(p.modbus.set_self_consumption.call_count, 1)
        self.assertFalse(p.store["export_active"])

    def test_a_flood_export_end_still_resets_its_floor(self):
        p, d = self._mk(flood_target=95.0)
        p._act_on_decision(d)
        self.assertEqual(p.modbus.set_self_consumption.call_count, 1)
        p._set_flood_prev_target.assert_called_once_with(None)
        p._trigger_event.assert_any_call("floodPreventionStopped")



class TestSavingSessionFlagEndsWhenAVppWindowOwnsTheExport(unittest.TestCase):
    """21-Sep-2026: a session ran 18:00-19:00 and an Axle VPP window took the
    export over at 18:28. Only a SELF_CONSUMPTION decision cleared the session
    flag, and the manager decided VPP_EXPORT until the VPP window ended, so the
    flag outlived the session by 33 minutes. The VPP end handed back at 19:32:23
    but _driven_export_owns_registers() stayed True until the 19:33 tick, which
    then ran a second, redundant hand-back."""

    def _mk(self, session_live):
        from battery_manager import Decision
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        m = p.modbus  = MagicMock()
        m.connected   = True
        m.set_self_consumption.return_value = True
        p.latest_inverter_data = {"batterySoc": 70.0, "emsWorkMode": "Max Self Consumption"}
        p.store = {
            "import_active":                False,
            "export_active":                True,
            "saving_session_export_active": True,
            "happy_hour_import_active":     False,
            "solar_overflow_active":        False,
            "flood_prev_target_soc":        None,
            "import_target_soc":            0.0,
            "import_scheduled_time":        None,
            "vpp_handback_pending":         False,
            "vpp_state":                    plugin.VPP_ACTIVE,
        }
        p._drive_vpp_export       = MagicMock()
        p._trigger_event          = MagicMock()
        window = {"id": "s1", "start": None, "end": None} if session_live else None
        p._saving_session_window  = MagicMock(return_value=window)
        return p, Decision

    def test_the_flag_clears_once_the_session_has_ended_under_a_vpp_window(self):
        p, Decision = self._mk(session_live=False)
        p._act_on_decision(Decision(action=plugin.ACTION_VPP_EXPORT, reason="vpp"))
        self.assertFalse(p.store["saving_session_export_active"])
        p._drive_vpp_export.assert_called_once()
        # The VPP window is still driving, so nothing is written here.
        p.modbus.set_self_consumption.assert_not_called()
        self.assertTrue(p._driven_export_owns_registers())   # the VPP owns them

    def test_nothing_owns_the_registers_once_the_vpp_window_ends(self):
        p, Decision = self._mk(session_live=False)
        p._act_on_decision(Decision(action=plugin.ACTION_VPP_EXPORT, reason="vpp"))
        # _end_vpp_export: back to IDLE, export_active cleared, hand-back done.
        p.store["vpp_state"]     = plugin.VPP_IDLE
        p.store["export_active"] = False
        self.assertFalse(p._driven_export_owns_registers())
        # And the next SELF_CONSUMPTION tick does not hand back a second time.
        p._act_on_decision(Decision(action=plugin.ACTION_SELF_CONSUMPTION, reason="sc"))
        p.modbus.set_self_consumption.assert_not_called()

    def test_a_live_session_keeps_its_flag_while_the_vpp_window_runs(self):
        """Overlapping windows: the session still owns its own tail."""
        p, Decision = self._mk(session_live=True)
        p._act_on_decision(Decision(action=plugin.ACTION_VPP_EXPORT, reason="vpp"))
        self.assertTrue(p.store["saving_session_export_active"])


class TestSecretsCoordsLeftAtZeroAreUnset(unittest.TestCase):
    """v5.117.0 — the example IndigoSecrets.py shipped LATITUDE/LONGITUDE 0.0,
    and the file wins over the Configure dialog, so the roof went to 0,0."""

    def test_both_zero_is_unset(self):
        self.assertEqual(plugin._usable_secrets_coords(0.0, 0.0), (None, None))
        self.assertEqual(plugin._usable_secrets_coords("0", "0.0"), (None, None))

    def test_blank_is_unset(self):
        self.assertEqual(plugin._usable_secrets_coords("", " "), (None, None))

    def test_a_real_position_passes_through(self):
        self.assertEqual(plugin._usable_secrets_coords(51.5007, -0.1246),
                         (51.5007, -0.1246))

    def test_one_zero_is_a_real_position(self):
        # On the equator or the Greenwich meridian is somewhere; only both is not.
        self.assertEqual(plugin._usable_secrets_coords(51.4779, 0.0), (51.4779, 0.0))

    def test_unset_stays_unset(self):
        self.assertEqual(plugin._usable_secrets_coords(None, None), (None, None))


class TestEmergencyImportEventOnlyForTheReserve(unittest.TestCase):
    """v5.117.0 — Emergency Import Triggered fired on every grid charge. It is
    for the power-cut reserve only (import_purpose "reserve")."""

    def _p(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p.modbus      = MagicMock()
        p.modbus.force_charge.return_value = True
        p.pluginPrefs = {"inverterMaxKw": "10.0"}
        p.latest_inverter_data = {}
        p._set_import_cutoff     = MagicMock()
        p._note_day_rate_import  = MagicMock()
        p._flux_owns_cheap_window = MagicMock(return_value=False)
        p._flux_preempt          = MagicMock()
        p.store = {
            "import_active":         False,
            "export_active":         False,
            "manager_paused":        False,
            "import_scheduled_time": None,
            "import_target_soc":     12.0,
            "had_import_today":      False,
            "vpp_state":             plugin.VPP_IDLE,
        }
        fired = []
        p._trigger_event = lambda name: fired.append(name)
        return p, fired

    def _start(self, purpose):
        p, fired = self._p()
        dec = MagicMock()
        dec.action         = plugin.ACTION_START_IMPORT
        dec.reason         = "test"
        dec.power_watts    = 10000
        dec.target_soc_pct = 52.0
        dec.import_purpose = purpose
        p._act_on_decision(dec)
        self.assertTrue(p.modbus.force_charge.called, "the charge itself still starts")
        return fired

    def test_reserve_import_fires_the_event(self):
        self.assertIn("emergencyImportTriggered", self._start("reserve"))

    def test_tomorrows_shortfall_does_not_fire_it(self):
        self.assertNotIn("emergencyImportTriggered", self._start("tomorrow"))

    def _scheduled(self, purpose):
        p, fired = self._p()
        dec = MagicMock()
        dec.action         = plugin.ACTION_SCHEDULE_IMPORT
        dec.reason         = "test"
        dec.scheduled_time = datetime.now(timezone.utc) - timedelta(minutes=1)
        dec.target_soc_pct = 40.0
        dec.import_purpose = purpose
        p._act_on_decision(dec)
        p._check_scheduled_import_impl()
        self.assertTrue(p.modbus.force_charge.called, "the schedule still fires")
        return fired, p

    def test_scheduled_reserve_import_fires_the_event(self):
        fired, p = self._scheduled("reserve")
        self.assertIn("emergencyImportTriggered", fired)
        self.assertNotIn("import_scheduled_purpose", p.store)

    def test_scheduled_tomorrow_import_does_not_fire_it(self):
        fired, _ = self._scheduled("tomorrow")
        self.assertNotIn("emergencyImportTriggered", fired)


class TestStormCheckNeedsAPosition(unittest.TestCase):
    """v5.117.0 — with no position anywhere the storm check fell back to
    coordinates baked into storm_watch.py, so a user with none set got storm
    warnings for somebody else's area. It now skips, with one INFO line."""

    def _p(self, prefs):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p._state_lock = threading.RLock()
        p.pluginPrefs = prefs
        p.store       = {"storm_level": "amber", "storm_alerted_level": "amber"}
        p._apply_storm_result = MagicMock()
        return p

    def _check(self, p, lat=None, lon=None):
        calls = []
        with patch.object(plugin, "SITE_LATITUDE", lat), \
             patch.object(plugin, "SITE_LONGITUDE", lon), \
             patch.object(plugin, "check_storm_level",
                          lambda *a, **k: calls.append((a, k)) or ("none", "ok")), \
             patch.object(plugin, "log") as log:
            p._check_storm_watch()
        return calls, log

    def test_no_position_skips_the_check(self):
        p = self._p({"siteLatitude": "", "siteLongitude": ""})
        calls, log = self._check(p)
        self.assertEqual(calls, [], "no position must never poll a baked-in site")
        p._apply_storm_result.assert_not_called()
        self.assertEqual(p.store["storm_level"], "amber", "the stored level is left alone")
        self.assertEqual(log.call_count, 1)
        self.assertIn("Configure", log.call_args.args[0])
        self.assertNotIn("level", log.call_args.kwargs, "INFO, not a warning")

    def test_the_skip_is_logged_once(self):
        p = self._p({})
        self._check(p)
        _, log = self._check(p)
        log.assert_not_called()

    def test_a_dialog_position_is_polled(self):
        p = self._p({"siteLatitude": "52.5", "siteLongitude": "-1.5"})
        calls, _ = self._check(p)
        self.assertEqual(calls[0][0][:2], (52.5, -1.5))
        p._apply_storm_result.assert_called_once()




class TestImportsChargePvFirst(unittest.TestCase):
    """5.125.0. Every grid import runs in Charge PV First (0x04). In Grid First
    (0x03) the inverter held the panels at 0 W through the whole of the first
    Happy Hour (27-Sep-2026), because Grid First only lets the sun fill what the
    grid import cap cannot."""

    def _p(self, soc=50.0, batt_w=9900.0, pv_w=1700.0, active=True,
           mode=None, limit=10000, cutoff=100.0):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {"inverterMaxKw": "10.0", "batteryHealthCutoff": "1.0"}
        m = p.modbus  = MagicMock()
        m.connected   = True
        m.set_remote_ems_mode.return_value = True
        m.force_charge.return_value        = True
        # 5.136.0: the fallback reads the charge limit first. Here it is right,
        # so a shortfall is the mode's, as these tests assume.
        m.read_charge_limit.return_value   = limit
        p.latest_inverter_data = {"batterySoc": soc, "batteryPowerWatts": batt_w,
                                  "pvPowerWatts": pv_w}
        p.store = {"import_active": active, "export_active": False,
                   "import_power_w": limit, "import_charge_cutoff_pct": cutoff}
        if mode is not None:
            p.store["import_ems_mode"] = mode
        return p

    # --- the one door ---------------------------------------------------
    def test_force_charge_is_asked_for_pv_first(self):
        p = self._p(active=False)
        self.assertTrue(p._force_charge(10000, 95.0))
        self.assertTrue(p.modbus.force_charge.call_args.kwargs["pv_first"])
        self.assertEqual(p.store["import_ems_mode"], plugin.EMS_CHARGE_PV_FIRST)
        self.assertEqual(p.store["import_power_w"], 10000)

    def test_a_refused_charge_records_nothing(self):
        p = self._p(active=False)
        p.modbus.force_charge.return_value = False
        self.assertFalse(p._force_charge(10000, 95.0))
        self.assertNotIn("import_ems_mode", p.store)

    def test_every_import_goes_through_the_one_door(self):
        """No caller may reach modbus.force_charge except _force_charge itself,
        or it would start an import in a mode the verify pass does not expect."""
        import ast
        import _plugin_source
        tree = _plugin_source.plugin_tree()
        offenders = []
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef) or fn.name == "_force_charge":
                continue
            for node in ast.walk(fn):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "force_charge"
                        and isinstance(node.func.value, ast.Attribute)
                        and node.func.value.attr == "modbus"):
                    offenders.append(f"{fn.name}:{node.lineno}")
        self.assertEqual(offenders, [])
        callers = [fn.name for fn in ast.walk(tree)
                   if isinstance(fn, ast.FunctionDef)
                   and any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                           and n.func.attr == "_force_charge" for n in ast.walk(fn))]
        self.assertGreaterEqual(len(callers), 3, callers)

    def test_the_happy_hour_starts_in_pv_first(self):
        from battery_manager import Decision
        p = self._p(active=False)
        p.store.update({"happy_hour_import_active": False, "grid_import_daily_kwh": 3.0,
                        "import_target_soc": 0.0, "import_scheduled_time": None})
        p._set_import_cutoff = MagicMock()
        p._save_accumulators = MagicMock()
        p._trigger_event     = MagicMock()
        p._act_on_decision(Decision(action=plugin.ACTION_HAPPY_HOUR_IMPORT,
                                    reason="free", target_soc_pct=100.0,
                                    power_watts=10000))
        self.assertTrue(p.modbus.force_charge.call_args.kwargs["pv_first"])
        self.assertTrue(p.store["happy_hour_import_active"])

    # --- the verify pass ------------------------------------------------
    def _verify(self, p, actual_mode):
        p.modbus.read_ems_mode.return_value         = actual_mode
        p.modbus.read_charge_limit.return_value     = 10000
        p.modbus.read_discharge_limit.return_value  = 10000
        p.modbus.read_discharge_cutoff.return_value = 1.0
        p.modbus.read_charge_cutoff.return_value    = 100.0
        p._verify_ems_registers()

    def test_verify_holds_pv_first_during_an_import(self):
        p = self._p(mode=plugin.EMS_CHARGE_PV_FIRST)
        self._verify(p, plugin.EMS_CHARGE_PV_FIRST)
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_verify_moves_grid_first_to_pv_first(self):
        p = self._p(mode=plugin.EMS_CHARGE_PV_FIRST)
        self._verify(p, plugin.EMS_CHARGE_GRID_FIRST)
        p.modbus.set_remote_ems_mode.assert_called_once_with(plugin.EMS_CHARGE_PV_FIRST)

    def test_verify_leaves_a_fallen_back_import_in_grid_first(self):
        p = self._p(mode=plugin.EMS_CHARGE_GRID_FIRST)
        self._verify(p, plugin.EMS_CHARGE_GRID_FIRST)
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_an_import_with_no_record_expects_pv_first(self):
        p = self._p()
        self.assertEqual(p._import_ems_mode(), plugin.EMS_CHARGE_PV_FIRST)

    # --- the fallback ---------------------------------------------------
    def test_a_healthy_pv_first_charge_is_left_alone(self):
        p = self._p(batt_w=9900.0, pv_w=1700.0, mode=plugin.EMS_CHARGE_PV_FIRST)
        for _ in range(3):
            p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_a_battery_taking_only_the_sun_falls_back_after_two_passes(self):
        p = self._p(batt_w=1650.0, pv_w=1700.0, mode=plugin.EMS_CHARGE_PV_FIRST)
        p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_not_called()
        p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_called_once_with(plugin.EMS_CHARGE_GRID_FIRST)
        self.assertEqual(p.store["import_ems_mode"], plugin.EMS_CHARGE_GRID_FIRST)

    def test_a_dark_import_that_charges_nothing_falls_back(self):
        p = self._p(batt_w=0.0, pv_w=0.0, mode=plugin.EMS_CHARGE_PV_FIRST)
        p._check_pv_first_charge(); p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_called_once_with(plugin.EMS_CHARGE_GRID_FIRST)

    def test_a_slowed_battery_that_still_takes_grid_is_not_a_fault(self):
        """Cold or derated: 6 kW in with 2 kW of sun is the grid topping up."""
        p = self._p(batt_w=6000.0, pv_w=2000.0, mode=plugin.EMS_CHARGE_PV_FIRST)
        p._check_pv_first_charge(); p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_near_the_cutoff_the_slowdown_is_by_design(self):
        p = self._p(soc=97.5, batt_w=300.0, pv_w=1700.0, mode=plugin.EMS_CHARGE_PV_FIRST)
        p._check_pv_first_charge(); p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_one_healthy_pass_resets_the_count(self):
        p = self._p(batt_w=1650.0, pv_w=1700.0, mode=plugin.EMS_CHARGE_PV_FIRST)
        p._check_pv_first_charge()
        p.latest_inverter_data["batteryPowerWatts"] = 9900.0
        p._check_pv_first_charge()
        p.latest_inverter_data["batteryPowerWatts"] = 1650.0
        p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_no_import_no_judgment(self):
        p = self._p(active=False, batt_w=0.0, pv_w=0.0, mode=plugin.EMS_CHARGE_PV_FIRST)
        p._check_pv_first_charge(); p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_a_missing_reading_judges_nothing(self):
        p = self._p(mode=plugin.EMS_CHARGE_PV_FIRST)
        p.latest_inverter_data = {"batterySoc": 50.0}
        p._check_pv_first_charge(); p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_not_called()

    def test_a_grid_first_import_is_never_rechecked(self):
        p = self._p(batt_w=0.0, pv_w=0.0, mode=plugin.EMS_CHARGE_GRID_FIRST)
        p._check_pv_first_charge(); p._check_pv_first_charge()
        p.modbus.set_remote_ems_mode.assert_not_called()


class TestHappyHourEndAtTheEdgeIsNotAWarning(unittest.TestCase):
    """5.125.0. The 10 s backstop is normally first to see the window close; that
    is not an overrun and must not log a WARNING (27-Sep-2026 15:00:01)."""

    def _p(self, ended_s_ago):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        end = datetime.now(timezone.utc) - timedelta(seconds=ended_s_ago)
        p.store = {"happy_hour_import_active": True,
                   "happy_hour_used": {"day": "x", "spans": [
                       [(end - timedelta(hours=2)).isoformat(), end.isoformat()]]}}
        p._happy_hour_window     = lambda: None
        p._end_happy_hour_import = MagicMock()
        return p

    def _levels(self, ended_s_ago):
        p = self._p(ended_s_ago)
        with patch.object(plugin, "log") as lg:
            p._check_happy_hour_overrun()
        p._end_happy_hour_import.assert_called_once()
        return [c.kwargs.get("level") for c in lg.call_args_list], p

    def test_just_after_the_edge_is_info(self):
        levels, p = self._levels(2)
        self.assertNotIn("WARNING", levels)
        self.assertEqual(p._end_happy_hour_import.call_args.args[0], "the free hour ended")

    def test_a_real_overrun_still_warns(self):
        levels, p = self._levels(300)
        self.assertIn("WARNING", levels)

    def test_no_record_of_the_window_warns(self):
        p = self._p(2)
        p.store["happy_hour_used"] = {}
        with patch.object(plugin, "log") as lg:
            p._check_happy_hour_overrun()
        self.assertIn("WARNING", [c.kwargs.get("level") for c in lg.call_args_list])


class TestHappyHourSurvivesARestart(unittest.TestCase):
    """5.125.0. Only the Happy Hour flag came back after a restart, so the verify
    pass expected Self Consumption and switched the free charge off, and the Happy
    Hour branch, seeing its own flag already set, never started it again."""

    def _load(self, data):
        import json as _json
        tmp = _tmpdirs.mkdtemp()
        with open(os.path.join(tmp, "accumulators.json"), "w", encoding="utf-8") as fh:
            _json.dump(data, fh)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger        = MagicMock()
        p.pluginPrefs   = {"inverterMaxKw": "10.0"}
        p.store         = {}
        p._get_data_dir = lambda: tmp
        p._load_accumulators()
        return p

    def test_the_import_itself_comes_back(self):
        p = self._load({"happy_hour_import_active": True, "happy_hour_anchor_kwh": 4.0,
                        "happy_hour_target_soc": 95.0})
        self.assertTrue(p.store["import_active"])
        self.assertEqual(p.store["import_target_soc"], 95.0)
        self.assertEqual(p.store["import_power_w"], 10000)
        self.assertEqual(p._import_ems_mode(), plugin.EMS_CHARGE_PV_FIRST)

    def test_an_older_file_without_the_target_charges_to_full(self):
        p = self._load({"happy_hour_import_active": True, "happy_hour_anchor_kwh": 4.0})
        self.assertEqual(p.store["import_target_soc"], 100.0)

    def test_no_happy_hour_no_import(self):
        p = self._load({"happy_hour_import_active": False})
        self.assertNotIn("import_active", p.store)

if __name__ == "__main__":
    unittest.main(verbosity=2)

