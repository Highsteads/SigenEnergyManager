#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_review_2026_12_06_decisions.py
# Description: Pins six fixes from the 06-12-2026 deep review: the import check sized
#              against the right day after midnight (3), an unknown forecast never read
#              as zero sun (4), the pause hand-back confirmed and retried (5), the Flux
#              restart bar cleared once a sale is running again (6), the Kraken fallback
#              tariff detection (7) and the save-time range checks (11).
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.0

import json
import os
import sys
import _tmpdirs
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))

import test_plugin_daily_energy as DE      # noqa: E402  (the repo's own plugin factory)
import test_flux_supervisor as FS         # noqa: E402  (its pinned-clock supervisor harness)
import plugin                              # noqa: E402
import octopus_api                         # noqa: E402
from battery_manager import (              # noqa: E402
    ACTION_SELF_CONSUMPTION, ACTION_START_IMPORT,
    ACTION_START_EXPORT, ACTION_SAVING_SESSION, ACTION_SOLAR_OVERFLOW,
    BatteryManager, ManagerSnapshot, TariffData, TARIFF_FLUX, TARIFF_GO)

LONDON = ZoneInfo("Europe/London")
CAP    = 35.04
# The 1% health cutoff of these snapshots, in kWh. Since finding 29 (batch C) what
# sits under the discharge floor at dawn is not counted as there to be used.
FLOOR  = 0.01 * CAP


def _local(y, m, d, hh, mm=0):
    """A London wall-clock time as the UTC datetime the plugin passes around."""
    return datetime(y, m, d, hh, mm, tzinfo=LONDON).astimezone(timezone.utc)


def _flux(owns=False):
    return TariffData(tariff_key=TARIFF_FLUX, today_rate_p=24.4,
                      cheap_start="02:00", cheap_end="05:00")


def _snap(now, dawn_local, soc=30.0, today_kwh=0.0, tomorrow_kwh=0.0, **kw):
    """A night-time snapshot: flat 0.3 kWh per half hour, dawn at `dawn_local`."""
    base = dict(
        current_soc_pct=soc, capacity_kwh=CAP, efficiency=0.94,
        dawn_target_pct=15.0, health_cutoff_pct=1.0,
        weekday_kwh=22.0, monday_kwh=22.0, saturday_kwh=30.0, sunday_kwh=24.0,
        corrected_today_kwh=today_kwh, corrected_tomorrow_kwh=tomorrow_kwh,
        tariff=_flux(), consumption_profile=[0.30] * 48,
        dawn_times={dawn_local.strftime("%Y-%m-%d"): dawn_local.astimezone(timezone.utc)},
        now=now,
    )
    base.update(kw)
    return ManagerSnapshot(**base)


# ================================================================
# Finding 3 - the import check after local midnight
# ================================================================

class TestImportCheckUsesTheDayTheDawnFallsOn(unittest.TestCase):
    """At 03:00 the battery is projected to THIS morning's dawn, so the day to cover
    is today. It used tomorrow's forecast and tomorrow's need at every hour."""

    def setUp(self):
        self.bm = BatteryManager()

    # Tuesday 8 December 2026, 03:00 GMT; dawn at 08:00 the same morning.
    NOW  = _local(2026, 12, 8, 3)
    DAWN = datetime(2026, 12, 8, 8, tzinfo=LONDON)

    def test_sunny_today_and_dull_tomorrow_buys_nothing_at_3am(self):
        snap = _snap(self.NOW, self.DAWN, today_kwh=40.0, tomorrow_kwh=2.0,
                     forecast_date="2026-12-08")
        bal = self.bm._calculate_24h_balance(snap)
        self.assertTrue(bal.refill_is_today)
        self.assertAlmostEqual(bal.tomorrow_solar_kwh, 40.0)     # today's sun
        self.assertFalse(bal.import_needed)
        self.assertEqual(bal.import_kwh, 0.0)

    def test_dull_today_and_sunny_tomorrow_buys_for_today_at_3am(self):
        snap = _snap(self.NOW, self.DAWN, today_kwh=2.0, tomorrow_kwh=40.0,
                     forecast_date="2026-12-08")
        bal = self.bm._calculate_24h_balance(snap)
        # 10.51 kWh now, less five hours at 0.6 kWh = 7.51 at dawn, of which the
        # floor's 0.35 cannot be drawn, plus 2 of sun, against a 22 kWh Tuesday.
        self.assertTrue(bal.import_needed)
        self.assertAlmostEqual(bal.import_kwh, 12.49 + FLOOR, places=1)
        self.assertAlmostEqual(bal.tomorrow_solar_kwh, 2.0)

    def test_the_cheap_window_fallback_charge_is_sized_from_today(self):
        """The one path where this number sets the charge: Flux not running 2am."""
        dull = _snap(self.NOW, self.DAWN, today_kwh=2.0, tomorrow_kwh=40.0,
                     forecast_date="2026-12-08")
        d = self.bm.evaluate(dull)
        self.assertEqual(d.action, ACTION_START_IMPORT)
        self.assertAlmostEqual(d.target_soc_pct, 30.0 + (12.49 + FLOOR) / CAP * 100.0 + 2.0,
                               delta=0.3)
        sunny = _snap(self.NOW, self.DAWN, today_kwh=40.0, tomorrow_kwh=2.0,
                      forecast_date="2026-12-08")
        d = self.bm.evaluate(sunny)
        self.assertEqual(d.action, ACTION_START_IMPORT)          # holding, not buying
        self.assertLessEqual(d.target_soc_pct, 30.5)
        self.assertNotIn("tomorrow", d.reason)

    def test_the_need_is_todays_weekday_not_tomorrows(self):
        """Saturday 12 December at 03:00: today is a 30 kWh Saturday, tomorrow a 24 kWh
        Sunday."""
        now  = _local(2026, 12, 12, 3)
        dawn = datetime(2026, 12, 12, 8, tzinfo=LONDON)
        bal = self.bm._calculate_24h_balance(
            _snap(now, dawn, today_kwh=5.0, tomorrow_kwh=5.0, forecast_date="2026-12-12"))
        self.assertAlmostEqual(bal.tomorrow_need_kwh, 30.0)
        self.assertAlmostEqual(bal.import_kwh, 30.0 - (7.51 - FLOOR + 5.0), places=1)

    def test_the_need_is_todays_measured_one_when_it_was_measured(self):
        """Used so far plus the profile's remainder, as need_24h_kwh already is."""
        snap = _snap(self.NOW, self.DAWN, today_kwh=2.0, tomorrow_kwh=40.0,
                     forecast_date="2026-12-08", home_today_kwh=2.0)
        bal = self.bm._calculate_24h_balance(snap)
        self.assertTrue(bal.need_today_measured)
        self.assertAlmostEqual(bal.tomorrow_need_kwh, 2.0 + 22.0 * 42 / 48, delta=0.06)

    def test_before_midnight_still_uses_tomorrows_sun_and_need(self):
        """Friday 11 December, 22:00: the path this fix must not move."""
        now  = _local(2026, 12, 11, 22)
        dawn = datetime(2026, 12, 12, 8, tzinfo=LONDON)
        snap = _snap(now, dawn, today_kwh=40.0, tomorrow_kwh=2.0, forecast_date="2026-12-11")
        bal = self.bm._calculate_24h_balance(snap)
        self.assertFalse(bal.refill_is_today)
        self.assertAlmostEqual(bal.tomorrow_solar_kwh, 2.0)
        self.assertAlmostEqual(bal.tomorrow_need_kwh, 30.0)      # Saturday's
        # 10.51 kWh less ten hours at 0.6 = 4.51 at dawn, plus 2: 23.49 short.
        self.assertAlmostEqual(bal.import_kwh, 30.0 - (4.51 - FLOOR + 2.0), places=1)
        # And a snapshot with no forecast date (every older harness) reads the same.
        legacy = _snap(now, dawn, today_kwh=40.0, tomorrow_kwh=2.0)
        self.assertEqual(self.bm._calculate_24h_balance(legacy), bal)

    def test_summer_time_just_after_local_midnight(self):
        """16 June 2026, 00:30 BST is 23:30 UTC on the 15th: the UTC date is still
        yesterday, the local day and its dawn are the 16th."""
        now  = _local(2026, 6, 16, 0, 30)
        self.assertEqual(now.date().isoformat(), "2026-06-15")
        dawn = datetime(2026, 6, 16, 5, tzinfo=LONDON)
        sunny = _snap(now, dawn, soc=30.0, today_kwh=60.0, tomorrow_kwh=3.0,
                      forecast_date="2026-06-16")
        bal = self.bm._calculate_24h_balance(sunny)
        self.assertTrue(bal.refill_is_today)
        self.assertAlmostEqual(bal.tomorrow_solar_kwh, 60.0)
        self.assertFalse(bal.import_needed)
        dull = _snap(now, dawn, soc=30.0, today_kwh=3.0, tomorrow_kwh=60.0,
                     forecast_date="2026-06-16")
        bal = self.bm._calculate_24h_balance(dull)
        self.assertTrue(bal.import_needed)
        # 10.51 less four and a half hours at 0.6 = 7.81 at dawn, plus 3, against 22.
        self.assertAlmostEqual(bal.import_kwh, 22.0 - (7.81 - FLOOR + 3.0), places=1)

    def test_a_forecast_still_dated_yesterday_gives_todays_sun_from_its_tomorrow(self):
        """00:10, before the first fetch of the new day: the forecast held is still
        yesterday's, so its "tomorrow" is today and its "today" is over."""
        now  = _local(2026, 12, 8, 0, 10)
        snap = _snap(now, self.DAWN, today_kwh=2.0, tomorrow_kwh=40.0,
                     forecast_date="2026-12-07")
        bal = self.bm._calculate_24h_balance(snap)
        self.assertTrue(bal.refill_is_today)
        self.assertAlmostEqual(bal.tomorrow_solar_kwh, 40.0)
        self.assertFalse(bal.import_needed)

    def test_the_flood_gate_and_the_import_check_judge_the_same_day(self):
        snap = _snap(self.NOW, self.DAWN, soc=80.0, today_kwh=33.0, tomorrow_kwh=90.0,
                     forecast_date="2026-12-08", export_enabled=True)
        bal = self.bm._calculate_24h_balance(snap)
        solar, need, _vpp = self.bm._refill_day_view(snap, bal)
        self.assertAlmostEqual(solar, bal.tomorrow_solar_kwh)
        self.assertAlmostEqual(need, bal.tomorrow_need_kwh)
        self.assertAlmostEqual(solar, 33.0)


# ================================================================
# Finding 4 - an unknown forecast is not a forecast of zero sun
# ================================================================

class TestAnUnknownForecastIsNotZeroSun(unittest.TestCase):

    NOW  = _local(2026, 12, 8, 3)
    DAWN = datetime(2026, 12, 8, 8, tzinfo=LONDON)

    def setUp(self):
        self.bm = BatteryManager()

    def _empty(self, **kw):
        """What the snapshot looks like on the empty forecast of a failed fetch."""
        base = dict(current_soc_pct=30.0, capacity_kwh=CAP, efficiency=0.94,
                    dawn_target_pct=15.0, health_cutoff_pct=1.0,
                    weekday_kwh=22.0, monday_kwh=22.0, saturday_kwh=30.0, sunday_kwh=24.0,
                    corrected_today_kwh=0.0, corrected_tomorrow_kwh=0.0,
                    tariff=_flux(), consumption_profile=[0.30] * 48,
                    dawn_times={}, forecast_p50={}, now=self.NOW,
                    forecast_date="", forecast_valid=False)
        base.update(kw)
        return ManagerSnapshot(**base)

    def test_the_last_weeks_average_stands_in_and_the_reason_says_so(self):
        """A summer week averaging 35 kWh a day: zero sun would have bought the day."""
        snap = self._empty(recent_pv_mean_kwh=35.0, cheap_window_min_pct=20.0)
        bal = self.bm._calculate_24h_balance(snap)
        self.assertEqual(bal.solar_basis, "average")
        self.assertAlmostEqual(bal.solar_used_kwh, 35.0)
        self.assertFalse(bal.import_needed)
        d = self.bm.evaluate(snap)
        self.assertEqual(d.action, ACTION_START_IMPORT)          # the cheap-window hold
        self.assertLessEqual(d.target_soc_pct, 30.5)
        self.assertIn("forecast unavailable, using the last week's average sun", d.reason)

    def test_a_dull_weeks_average_still_buys_and_says_what_it_used(self):
        snap = self._empty(recent_pv_mean_kwh=3.0)
        bal = self.bm._calculate_24h_balance(snap)
        self.assertTrue(bal.import_needed)
        self.assertAlmostEqual(bal.solar_used_kwh, 3.0)
        self.assertGreater(bal.import_kwh, 0.0)
        self.assertLess(bal.import_kwh, 22.0)                    # not the whole day
        d = self.bm.evaluate(snap)
        self.assertEqual(d.action, ACTION_START_IMPORT)
        self.assertIn("forecast unavailable, using the last week's average sun", d.reason)
        self.assertIn("about 3 kWh a day", d.reason)

    def test_with_no_average_either_only_the_minimum_and_the_reserve_are_bought(self):
        snap = self._empty(current_soc_pct=10.0, cheap_window_min_pct=20.0)
        bal = self.bm._calculate_24h_balance(snap)
        self.assertEqual(bal.solar_basis, "unknown")
        self.assertFalse(bal.import_needed)
        self.assertEqual(bal.import_kwh, 0.0)
        self.assertEqual(bal.import_kwh_grid, 0.0)
        d = self.bm.evaluate(snap)
        self.assertEqual(d.action, ACTION_START_IMPORT)
        self.assertAlmostEqual(d.target_soc_pct, 20.0)           # the agreed minimum
        self.assertNotIn("tomorrow (", d.reason)
        self.assertIn("forecast unavailable", d.reason)
        self.assertEqual(d.import_kwh, 0.0)

    def test_on_the_old_code_path_zero_sun_would_have_bought_to_the_ceiling(self):
        """The fault itself: the same snapshot read as a real forecast of 0 kWh."""
        snap = self._empty(current_soc_pct=10.0, cheap_window_min_pct=20.0,
                           forecast_valid=True, forecast_date="2026-12-08")
        d = self.bm.evaluate(snap)
        self.assertGreater(d.target_soc_pct, 60.0)

    def test_outside_the_cheap_window_nothing_is_scheduled_and_it_does_not_read_sufficient(self):
        now  = _local(2026, 12, 7, 21)
        snap = self._empty(now=now)
        d = self.bm.evaluate(snap)
        self.assertEqual(d.action, ACTION_SELF_CONSUMPTION)
        self.assertNotIn("24h sufficient", d.reason)
        self.assertIn("forecast unavailable", d.reason)
        self.assertFalse(d.import_held)

    def test_go_buys_the_reserve_in_its_window_and_nothing_more(self):
        go = TariffData(tariff_key=TARIFF_GO, today_rate_p=28.0,
                        cheap_start="00:30", cheap_end="05:30")
        d = self.bm.evaluate(self._empty(tariff=go, current_soc_pct=8.0))
        self.assertEqual(d.action, ACTION_START_IMPORT)
        self.assertAlmostEqual(d.target_soc_pct, 17.0)           # reserve + 2
        d = self.bm.evaluate(self._empty(tariff=go, current_soc_pct=40.0))
        self.assertEqual(d.action, ACTION_SELF_CONSUMPTION)
        self.assertNotIn("24h sufficient", d.reason)

    def test_a_partial_forecast_is_not_trusted_for_the_import_either(self):
        """A partial fetch reads low. Its figure is still what the flood gate sees."""
        snap = self._empty(forecast_date="2026-12-08", corrected_today_kwh=4.0,
                           dawn_times={"2026-12-08": self.DAWN.astimezone(timezone.utc)},
                           recent_pv_mean_kwh=30.0)
        bal = self.bm._calculate_24h_balance(snap)
        self.assertEqual(bal.solar_basis, "average")
        self.assertAlmostEqual(bal.solar_used_kwh, 30.0)
        self.assertAlmostEqual(bal.tomorrow_solar_kwh, 4.0)

    def test_a_valid_forecast_that_does_not_cover_the_refill_day_is_unknown_too(self):
        snap = _snap(self.NOW, self.DAWN, today_kwh=40.0, tomorrow_kwh=40.0,
                     forecast_date="2026-12-05")
        bal = self.bm._calculate_24h_balance(snap)
        self.assertEqual(bal.solar_basis, "unknown")
        self.assertEqual(bal.tomorrow_solar_kwh, 0.0)

    def test_the_flood_gate_never_exports_on_the_average(self):
        """A sunny week's average must not authorise a night pre-drain."""
        snap = self._empty(current_soc_pct=90.0, export_enabled=True,
                           recent_pv_mean_kwh=80.0, now=_local(2026, 6, 15, 23),
                           tariff=TariffData(tariff_key="tracker", today_rate_p=25.0))
        d = self.bm.evaluate(snap)
        self.assertNotEqual(d.action, ACTION_START_EXPORT)
        self.assertFalse(self.bm.compute_flood_preview(snap)["would_fire"])

    def test_a_saving_session_does_not_export_on_an_unknown_forecast(self):
        for mean in (None, 80.0):
            snap = self._empty(current_soc_pct=90.0, export_enabled=True,
                               saving_session_active=True, recent_pv_mean_kwh=mean,
                               now=_local(2026, 12, 7, 18))
            d = self.bm.evaluate(snap)
            self.assertNotEqual(d.action, ACTION_SAVING_SESSION)
            self.assertIn("forecast is unavailable", d.reason)

    def test_daytime_overflow_export_stays_off_when_the_forecast_is_unknown(self):
        snap = self._empty(current_soc_pct=95.0, export_enabled=True, pv_watts=9000,
                           recent_pv_mean_kwh=80.0, now=_local(2026, 6, 15, 12))
        self.assertNotEqual(self.bm.evaluate(snap).action, ACTION_SOLAR_OVERFLOW)

    def test_a_known_forecast_is_untouched_by_a_mean_passed_alongside_it(self):
        snap = _snap(self.NOW, self.DAWN, today_kwh=2.0, tomorrow_kwh=40.0,
                     forecast_date="2026-12-08", recent_pv_mean_kwh=99.0)
        bal = self.bm._calculate_24h_balance(snap)
        self.assertEqual(bal.solar_basis, "forecast")
        self.assertAlmostEqual(bal.solar_used_kwh, 2.0)
        self.assertNotIn("forecast unavailable", self.bm.evaluate(snap).reason)


class TestThePluginSaysWhetherThereIsAForecast(unittest.TestCase):
    """plugin.py owns the test; the snapshot carries the answer."""

    TODAY = "2026-12-08"

    def setUp(self):
        self.dd = _tmpdirs.mkdtemp()
        self.p  = DE._mk(self.dd)

    def _good(self):
        return {"forecastDate": self.TODAY, "forecastStatus": "OK",
                "correctedTodayKwh": 4.0, "correctedTomorrowKwh": 6.0,
                "_hourly_p50_today": {self.TODAY + " 12:00:00": 900},
                "_hourly_p50_tomorrow": {"2026-12-09 12:00:00": 1200},
                "_dawn_times": {}}

    def test_a_complete_dated_forecast_is_valid(self):
        self.p.latest_forecast_data = self._good()
        self.assertEqual(self.p._forecast_validity(), (self.TODAY, True))
        self.p.latest_forecast_data["forecastStatus"] = "OK (cached - downloads failing)"
        self.assertEqual(self.p._forecast_validity(), (self.TODAY, True))

    def test_each_way_of_having_no_forecast_is_not_valid(self):
        cases = {
            "nothing fetched yet":   lambda f: f.clear(),
            "no date":               lambda f: f.update(forecastDate=""),
            "no data status":        lambda f: f.update(forecastStatus="No data: Fetch error"),
            "partial status":        lambda f: f.update(forecastStatus="Partial 3/4"),
            "no hours for its day":  lambda f: f.update(_hourly_p50_today={}),
            "hours for another day": lambda f: f.update(
                _hourly_p50_today={"2026-12-07 12:00:00": 900}),
            "no hours for the next": lambda f: f.update(_hourly_p50_tomorrow={}),
        }
        for name, spoil in cases.items():
            fc = self._good()
            spoil(fc)
            self.p.latest_forecast_data = fc
            self.assertFalse(self.p._forecast_validity()[1], name)

    def test_the_real_empty_forecast_is_not_valid(self):
        import openmeteo_forecast as omf
        fc = omf.OpenMeteoForecast.__new__(omf.OpenMeteoForecast)
        fc.logger = MagicMock()
        self.p.latest_forecast_data = fc._empty_forecast("All array fetches failed")
        self.assertEqual(self.p._forecast_validity(), ("", False))

    def _history(self, rows):
        with open(os.path.join(self.dd, "daily_history.json"), "w", encoding="utf-8") as fh:
            json.dump([{"date": d, "pv_kwh": pv, **extra} for d, pv, extra in rows], fh)

    def test_the_weekly_mean_is_the_settled_days_of_the_last_week(self):
        self._history([
            ("2026-11-30", 50.0, {}),                       # eight days back: out
            ("2026-12-01", 3.0, {}), ("2026-12-02", 5.0, {}),
            ("2026-12-03", 99.0, {"energy_partial": True}), # partial: out
            ("2026-12-04", 2.0, {}), ("2026-12-05", 4.0, {}),
            ("2026-12-05", 4.0, {}),                        # written twice: once
            ("2026-12-06", None, {}),                       # no figure: out
            ("2026-12-07", 6.0, {}),
            ("2026-12-08", 77.0, {}),                       # today: out
        ])
        with patch.object(plugin, "_local_today_str", return_value=self.TODAY):
            self.assertAlmostEqual(self.p._recent_pv_mean_kwh(), 4.0)
            os.remove(os.path.join(self.dd, "daily_history.json"))
            self.assertAlmostEqual(self.p._recent_pv_mean_kwh(), 4.0)   # kept for the day

    def test_too_few_days_or_no_file_is_unknown_never_zero(self):
        with patch.object(plugin, "_local_today_str", return_value=self.TODAY):
            self.assertIsNone(self.p._recent_pv_mean_kwh())
        p2 = DE._mk(self.dd)
        self._history([("2026-12-05", 4.0, {}), ("2026-12-06", 2.0, {}), ("2026-12-07", 6.0, {})])
        with patch.object(plugin, "_local_today_str", return_value=self.TODAY):
            self.assertIsNone(p2._recent_pv_mean_kwh())


class TestTheSnapshotCarriesTheForecastVerdict(unittest.TestCase):

    def _snapshot(self, forecast, history=None):
        dd = _tmpdirs.mkdtemp()
        p  = DE._mk(dd)
        p.debug = False
        p.latest_forecast_data = forecast
        p.store.update({"export_active": False, "vpp_active": False,
                        "solar_overflow_active": False, "solar_overflow_charge_cap_w": 0,
                        "import_active": False, "import_scheduled_time": None})
        if history is not None:
            with open(os.path.join(dd, "daily_history.json"), "w", encoding="utf-8") as fh:
                json.dump(history, fh)
        for name, value in (("_event_cover", None), ("_compute_vpp_export_by_date", (0.0, 0.0)),
                            ("_saving_session_window", None), ("_happy_hour_window", None),
                            ("_next_happy_hour_today", (None, 0.0)), ("_dawn_target_pct", 15.0),
                            ("_policy_discharge_floor_pct", 15.0), ("_wear_p_per_kwh", 2.0),
                            ("_flux_owns_cheap_window", False), ("_cheap_window_minimum_pct", 0.0),
                            ("_build_tariff_data", _flux()), ("_day_profiles", {}),
                            ("_vpp_flux_carries", False), ("_home_today_measured_kwh", None)):
            setattr(p, name, MagicMock(return_value=value))
        return p._build_manager_snapshot(40.0, False, 0.0)

    def test_a_healthy_forecast_for_today_is_passed_as_valid_and_reads_no_history(self):
        today = plugin._local_today_str()
        fc = {"forecastDate": today, "forecastStatus": "OK", "correctedTodayKwh": 4.0,
              "correctedTomorrowKwh": 6.0, "_hourly_p50_today": {today + " 12:00:00": 900},
              "_hourly_p50_tomorrow": {"x": 1}}
        week = [{"date": (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=n)).strftime("%Y-%m-%d"),
                 "pv_kwh": 9.0} for n in range(1, 8)]
        snap = self._snapshot(fc, history=week)
        self.assertTrue(snap.forecast_valid)
        self.assertEqual(snap.forecast_date, today)
        self.assertIsNone(snap.recent_pv_mean_kwh)

    def test_the_empty_forecast_is_passed_as_unknown_with_the_weekly_mean(self):
        today = plugin._local_today_str()
        week = [{"date": (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=n)).strftime("%Y-%m-%d"),
                 "pv_kwh": 9.0} for n in range(1, 8)]
        empty = {"forecastDate": "", "forecastStatus": "No data: All array fetches failed",
                 "correctedTodayKwh": 0.0, "correctedTomorrowKwh": 0.0,
                 "_hourly_p50_today": {}, "_hourly_p50_tomorrow": {}, "_dawn_times": {}}
        snap = self._snapshot(empty, history=week)
        self.assertFalse(snap.forecast_valid)
        self.assertAlmostEqual(snap.recent_pv_mean_kwh, 9.0)
        bal = BatteryManager()._calculate_24h_balance(snap)
        self.assertEqual(bal.solar_basis, "average")
        self.assertAlmostEqual(bal.solar_used_kwh, 9.0)

    def test_the_empty_forecast_with_no_history_is_unknown_not_zero(self):
        snap = self._snapshot({}, history=None)
        self.assertFalse(snap.forecast_valid)
        self.assertIsNone(snap.recent_pv_mean_kwh)
        bal = BatteryManager()._calculate_24h_balance(snap)
        self.assertEqual(bal.solar_basis, "unknown")
        self.assertFalse(bal.import_needed)


# ================================================================
# Finding 5 - a pause whose hand-back did not land is retried
# ================================================================

def _mk():
    p = DE._mk(_tmpdirs.mkdtemp())
    p.debug = False
    return p


def _modbus(connected=True, sc_ok=True):
    m = MagicMock()
    m.connected = connected
    m.set_self_consumption.return_value = sc_ok
    m.set_discharge_cutoff.return_value = True
    m.set_charge_cutoff.return_value    = True
    return m


def _warnings(logged):
    return [c.args[0] for c in logged.call_args_list if c.kwargs.get("level") == "WARNING"]


class TestAPauseThatDidNotLandIsRetried(unittest.TestCase):
    """Pause called set_self_consumption(), threw the answer away and cleared
    import_active and export_active. A forced export or import whose hand-back
    write failed then ran on under a "Paused" label, with nothing left that would
    write Self Consumption again: the manager's own pass is gated while paused."""

    TICK_STAGES = ("_poll_modbus", "_refresh_forecast", "_cold_warmup_tick",
                   "_flux_supervisor_tick", "_vpp_watch_carried_window",
                   "_stop_overnight_charge_at_cutoff", "_evaluate_manager",
                   "_start_octopus_refresh", "_refresh_consumption_profile",
                   "_settle_whole_house_costs", "_poll_vpp", "_save_accumulators",
                   "_publish_house_cost", "_save_house_cost", "_check_midnight",
                   "_check_scheduled_import", "_check_storm_watch",
                   "_check_saving_sessions", "_check_free_hour_credits",
                   "_log_halfhourly_to_db", "_write_energy_summary_variables",
                   "_scan_axle_mail", "_poll_axle_account",
                   "_check_happy_hour_overrun", "_check_ledger_freshness")

    def _plugin(self, modbus):
        p = _mk()
        p.modbus = modbus
        p.flux_executor = None
        p._write_policy_floors   = MagicMock(return_value=5.0)
        p._set_flood_prev_target = MagicMock()
        p._set_import_cutoff     = MagicMock()
        p.store.update({"vpp_state": plugin.VPP_IDLE, "vpp_event": None,
                        "vpp_active": False, "vpp_handback_pending": False,
                        "import_scheduled_time": None, "manager_paused": True,
                        "import_active": False, "export_active": True})
        return p

    def test_a_refused_hand_back_is_owed_and_the_next_tick_pays_it(self):
        m = _modbus(sc_ok=False)
        p = self._plugin(m)
        with patch.object(plugin, "log") as logged:
            p._disengage_to_safe_baseline("Pause")
        self.assertTrue(p.store["vpp_handback_pending"])
        self.assertFalse(p.store["export_active"])      # the flags still clear
        self.assertTrue(any("NOT confirmed" in w for w in _warnings(logged)),
                        _warnings(logged))
        # The inverter answers on a later tick: written again, and the debt is gone.
        m.set_self_consumption.reset_mock()
        m.set_self_consumption.return_value = True
        with patch.object(plugin, "vpp_log"):
            p._retry_vpp_handback()
        m.set_self_consumption.assert_called_once_with()
        self.assertFalse(p.store["vpp_handback_pending"])
        # ... and it does not write again once it has landed.
        with patch.object(plugin, "vpp_log"):
            p._retry_vpp_handback()
        m.set_self_consumption.assert_called_once_with()

    def test_a_hand_back_that_keeps_failing_stays_owed(self):
        m = _modbus(sc_ok=False)
        p = self._plugin(m)
        with patch.object(plugin, "log"):
            p._disengage_to_safe_baseline("Pause")
        with patch.object(plugin, "vpp_log"):
            p._retry_vpp_handback()
            p._retry_vpp_handback()
        self.assertEqual(m.set_self_consumption.call_count, 3)
        self.assertTrue(p.store["vpp_handback_pending"])

    def test_pausing_with_the_inverter_offline_is_owed_until_it_is_back(self):
        m = _modbus(connected=False)
        p = self._plugin(m)
        with patch.object(plugin, "log"):
            p._disengage_to_safe_baseline("Pause")
        m.set_self_consumption.assert_not_called()
        self.assertTrue(p.store["vpp_handback_pending"])
        with patch.object(plugin, "vpp_log"):
            p._retry_vpp_handback()                 # still offline: waits, no write
        m.set_self_consumption.assert_not_called()
        self.assertTrue(p.store["vpp_handback_pending"])
        m.connected = True                          # the socket is back
        with patch.object(plugin, "vpp_log"):
            p._retry_vpp_handback()
        m.set_self_consumption.assert_called_once_with()
        self.assertFalse(p.store["vpp_handback_pending"])

    def test_a_write_that_raises_is_owed_too(self):
        m = _modbus()
        m.set_self_consumption.side_effect = OSError("socket closed")
        p = self._plugin(m)
        with patch.object(plugin, "log"):
            p._disengage_to_safe_baseline("Pause")
        self.assertTrue(p.store["vpp_handback_pending"])

    def test_a_confirmed_hand_back_owes_nothing(self):
        m = _modbus()
        p = self._plugin(m)
        with patch.object(plugin, "log") as logged:
            p._disengage_to_safe_baseline("Pause")
        m.set_self_consumption.assert_called_once_with()
        self.assertFalse(p.store["vpp_handback_pending"])
        self.assertFalse(any("NOT confirmed" in w for w in _warnings(logged)))

    def test_a_stale_debt_is_cleared_by_a_confirmed_pause(self):
        m = _modbus()
        p = self._plugin(m)
        p.store["vpp_handback_pending"] = True
        with patch.object(plugin, "log"):
            p._disengage_to_safe_baseline("Pause")
        self.assertFalse(p.store["vpp_handback_pending"])

    def test_sleep_uses_the_same_rule(self):
        m = _modbus(sc_ok=False)
        p = self._plugin(m)
        p.store["manager_paused"] = False
        with patch.object(plugin, "log"):
            p._disengage_to_safe_baseline("Sleep")
        self.assertTrue(p.store["vpp_handback_pending"])

    def test_the_real_pause_path_leaves_the_debt_for_the_tick(self):
        """Through _set_manager_paused, the path the Pause action and the
        sigen_manager_paused variable both take."""
        m = _modbus(sc_ok=False)
        p = self._plugin(m)
        p.store["manager_paused"] = False
        p._flux_preempt = MagicMock()
        p._ensure_var   = MagicMock(return_value=0)
        with patch.object(plugin, "log"):
            p._set_manager_paused(True, "Pause action")
        self.assertTrue(p.store["manager_paused"])
        self.assertTrue(p.store["vpp_handback_pending"])

    def test_the_tick_pays_the_debt_while_the_manager_is_paused(self):
        """_tick itself, every other stage stubbed: the retry is not behind the
        paused gate (that gate is inside the manager's evaluate)."""
        m = _modbus(sc_ok=False)
        p = self._plugin(m)
        with patch.object(plugin, "log"):
            p._disengage_to_safe_baseline("Pause")
        self.assertTrue(p.store["manager_paused"])
        self.assertTrue(p.store["vpp_handback_pending"])
        for name in self.TICK_STAGES:
            setattr(p, name, MagicMock())
        p._vpp_poll_interval        = MagicMock(return_value=60)
        p._saving_sessions_interval = MagicMock(return_value=3600)
        now = 1_800_000_000.0
        for key in ("last_modbus", "last_forecast", "last_manager", "last_octopus",
                    "last_profile", "last_cost_settle", "last_vpp", "last_acc_save",
                    "last_storm_watch", "last_energy_var", "last_log_check",
                    "last_saving_sessions", "last_free_hour_check",
                    "last_house_cost_pub", "last_house_cost_save", "last_mail_scan",
                    "last_account_poll", "last_ledger_check"):
            p.store[key] = now
        m.set_self_consumption.reset_mock()
        m.set_self_consumption.return_value = True
        with patch.object(plugin, "_ensure_plugin_log", MagicMock()), \
                patch.object(plugin, "vpp_log"), patch.object(plugin, "log"):
            p._tick(now)
        m.set_self_consumption.assert_called_once_with()
        self.assertFalse(p.store["vpp_handback_pending"])
        self.assertTrue(p.store["manager_paused"])
        p._evaluate_manager.assert_not_called()

    def test_the_retry_does_not_write_over_a_live_flux_claim(self):
        """A debt that outlives the pause (the inverter was offline throughout)
        must not put Self Consumption over a Flux sale that has since started.
        Flux hands back for itself, confirmed, when it lets go."""
        m = _modbus()
        p = self._plugin(m)
        p.store.update({"manager_paused": False, "export_active": False,
                        "vpp_handback_pending": True})
        p.flux_executor = MagicMock()
        p.flux_executor.owns_control = True
        with patch.object(plugin, "vpp_log"):
            p._retry_vpp_handback()
        m.set_self_consumption.assert_not_called()
        self.assertFalse(p.store["vpp_handback_pending"])
        # Without a claim the same debt is paid as before.
        p.store["vpp_handback_pending"] = True
        p.flux_executor.owns_control = False
        with patch.object(plugin, "vpp_log"):
            p._retry_vpp_handback()
        m.set_self_consumption.assert_called_once_with()
        self.assertFalse(p.store["vpp_handback_pending"])


# ================================================================
# Finding 6 - the restart bar is for restarting, not for a sale that has restarted
# ================================================================

class TestARestartedSaleStopsAtTheTradeSizeAgain(FS._FluxCase):
    """Once a peak sale had stopped for being too small, the stamp that raises the
    bar to MIN_RESTART_KWH was never cleared, so a sale that had restarted at 1.0 kWh
    stopped again the moment the spare fell under 1.0, not under 0.5: the flip the
    bar was added to end, moved up by half a kilowatt-hour."""

    HHMM = (18, 4)
    fs   = plugin._flux_strategy

    def _probe(self, soc):
        p, when = self._at(self.HHMM, soc=soc)
        self._run(p, when)
        return p.store["flux_decision"]

    def _soc_selling(self, lo, hi):
        """An SOC whose first sale of the peak would be between lo and hi kWh."""
        for tenths in range(150, 900):
            d = self._probe(tenths / 10.0)
            if d.mode == self.fs.MODE_EXPORT and lo <= d.planned_kwh < hi:
                return tenths / 10.0
        self.fail(f"no SOC sells between {lo} and {hi} kWh")

    def _soc_too_small(self):
        """The middle of the SOCs that leave something spare, under the trade size."""
        tails = [t / 10.0 for t in range(150, 900)
                 if getattr(self._probe(t / 10.0), "sale_tail", False)]
        self.assertTrue(tails, "no SOC gave a too-small peak sale")
        return tails[len(tails) // 2]

    def _step(self, p, when, n, soc):
        """One supervisor pass, n half-minutes on, with the battery at `soc`."""
        at = when + timedelta(seconds=30 * n)
        p.modbus.soc = soc
        p.latest_inverter_data["batterySoc"] = soc
        p.latest_inverter_data["_read_at"]   = at.timestamp() - 1
        self._run(p, when, at=at)
        return p.store["flux_decision"]

    def setUp(self):
        self.big    = self._soc_selling(1.2, 1.5)
        self.middle = self._soc_selling(0.65, 0.85)   # over 0.5, under 1.0
        self.small  = self._soc_too_small()
        self.assertLess(self.small, self.middle)
        self.assertLess(self.middle, self.big)

    def test_the_whole_evening(self):
        EXPORT, HOUSE = self.fs.MODE_EXPORT, self.fs.MODE_SUPPLY_HOUSE
        p, when = self._at(self.HHMM, soc=self.big)

        d = self._step(p, when, 0, self.big)            # the first sale of the peak
        self.assertEqual(d.mode, EXPORT)
        self.assertIsNone(p.store.get("flux_sale_paused_at"))

        d = self._step(p, when, 1, self.small)          # run down under 0.5: stop
        self.assertEqual(d.mode, HOUSE)
        self.assertTrue(d.sale_tail)
        self.assertEqual(p.store["flux_sale_paused_at"], d.decision_at)

        d = self._step(p, when, 2, self.middle)         # 0.7 does not restart it
        self.assertEqual(d.mode, HOUSE)
        self.assertIsNotNone(p.store["flux_sale_paused_at"])

        d = self._step(p, when, 3, self.big)            # 1.0 or more does
        self.assertEqual(d.mode, EXPORT)
        self.assertIsNone(p.store["flux_sale_paused_at"],
                          "a sale that is running again is no longer a stopped sale")

        d = self._step(p, when, 4, self.middle)         # the fault: 0.7 stopped it
        self.assertEqual(d.mode, EXPORT,
                         "a restarted sale carries on down to the trade size")
        self.assertIsNone(p.store["flux_sale_paused_at"])

        d = self._step(p, when, 5, self.small)          # under 0.5: stops again
        self.assertEqual(d.mode, HOUSE)
        self.assertEqual(p.store["flux_sale_paused_at"], d.decision_at)

        d = self._step(p, when, 6, self.middle)         # and needs 1.0 again
        self.assertEqual(d.mode, HOUSE)
        d = self._step(p, when, 7, self.big)
        self.assertEqual(d.mode, EXPORT)

    def test_a_sale_planned_but_not_yet_on_the_inverter_keeps_the_bar(self):
        """The stamp goes when the sale is RUNNING. A plan the inverter has not
        acknowledged, or one waiting out a stand-down, has restarted nothing."""
        p, when = self._at(self.HHMM, soc=self.big)
        self._step(p, when, 0, self.big)
        d = self._step(p, when, 1, self.small)
        stamp = p.store["flux_sale_paused_at"]
        self.assertEqual(stamp, d.decision_at)

        p.flux_executor.next_result = "pending"
        d = self._step(p, when, 2, self.big)
        self.assertEqual(d.mode, self.fs.MODE_EXPORT)
        self.assertEqual(p.store["flux_sale_paused_at"], stamp)

        p.flux_executor.next_result = "applied"
        p.flux_executor._owns = False                   # given up; standing down
        p._flux_may_claim = MagicMock(return_value=False)
        d = self._step(p, when, 3, self.big)
        self.assertEqual(d.mode, self.fs.MODE_EXPORT)
        self.assertEqual(p.store["flux_sale_paused_at"], stamp)

        p._flux_may_claim = MagicMock(return_value=True)
        self._step(p, when, 4, self.big)
        self.assertIsNone(p.store["flux_sale_paused_at"])

    def test_running_the_house_does_not_clear_the_stamp(self):
        p, when = self._at(self.HHMM, soc=self.big)
        self._step(p, when, 0, self.big)
        self._step(p, when, 1, self.small)
        stamp = p.store["flux_sale_paused_at"]
        d = self._step(p, when, 2, self.middle)
        self.assertEqual(d.mode, self.fs.MODE_SUPPLY_HOUSE)
        self.assertTrue(d.owns)
        self.assertIsNotNone(stamp)
        self.assertIsNotNone(p.store["flux_sale_paused_at"])


# ================================================================
# Finding 7 - the Kraken fallback picks this meter's import agreement
# ================================================================

class _Reply:
    def __init__(self, payload, ok=True, status=200):
        self._p = payload
        self.ok = ok
        self.status_code = status

    def json(self):
        return self._p


OUR_MPAN    = "1234567890123"       # made-up meter numbers, as in test_octopus_api
EXPORT_MPAN = "1234567890999"
OTHER_MPAN  = "9999999999999"

FLUX_IMPORT = "E-1R-FLUX-IMPORT-23-02-14-F"
FLUX_EXPORT = "E-1R-FLUX-EXPORT-23-02-14-F"


def _agreement(mpan, code):
    node = {"tariff": {"displayName": "x", "productCode": "x", "tariffCode": code}}
    if mpan is not None:
        node["meterPoint"] = {"mpan": mpan}
    return node


def _account(*agreements):
    return {"data": {"account": {"electricityAgreements": list(agreements)}}}


class TestTheKrakenFallbackFindsTheImportTariff(unittest.TestCase):
    """The fallback took the FIRST agreement Kraken listed, whatever meter it was
    for and whether or not it could be classified. With the export agreement
    first, the house's tariff became "unknown", and the planner's unknown branch
    buys on demand at the day rate. The REST path has had both guards all along."""

    def setUp(self):
        self._orig = octopus_api.requests
        octopus_api.requests = MagicMock()

    def tearDown(self):
        octopus_api.requests = self._orig

    def _api(self, mpan=OUR_MPAN):
        api = octopus_api.OctopusAPI(api_key="k", account_id="A-TEST", mpan=mpan,
                                     serial="21M0", export_mpan=EXPORT_MPAN,
                                     export_serial="21M0")
        api.logger = MagicMock()
        api._get_kraken_token = lambda: "tok"
        return api

    def _answer(self, *agreements):
        octopus_api.requests.post.return_value = _Reply(_account(*agreements))

    def test_an_export_agreement_listed_first_is_not_the_house_tariff(self):
        self._answer(_agreement(EXPORT_MPAN, FLUX_EXPORT),
                     _agreement(OUR_MPAN, FLUX_IMPORT))
        info = self._api()._detect_tariff_from_kraken()
        self.assertEqual(info["tariff_key"], octopus_api.TARIFF_FLUX)
        self.assertEqual(info["tariff_code"], FLUX_IMPORT)
        self.assertEqual(info["product_code"], "FLUX-IMPORT-23-02-14")

    def test_with_the_meter_known_the_export_agreement_is_not_even_classified(self):
        """So the loud "unrecognised tariff" warning is not raised about it."""
        self._answer(_agreement(EXPORT_MPAN, FLUX_EXPORT),
                     _agreement(OUR_MPAN, FLUX_IMPORT))
        api = self._api()
        api._detect_tariff_from_kraken()
        api.logger.warning.assert_not_called()

    def test_with_no_meter_configured_an_unclassifiable_one_is_passed_over(self):
        self._answer(_agreement(EXPORT_MPAN, FLUX_EXPORT),
                     _agreement(OUR_MPAN, FLUX_IMPORT))
        info = self._api(mpan="")._detect_tariff_from_kraken()
        self.assertEqual(info["tariff_key"], octopus_api.TARIFF_FLUX)
        self.assertEqual(info["tariff_code"], FLUX_IMPORT)

    def test_another_propertys_import_tariff_is_not_this_houses(self):
        self._answer(_agreement(OTHER_MPAN, "E-1R-AGILE-24-10-01-F"),
                     _agreement(OUR_MPAN, FLUX_IMPORT))
        info = self._api()._detect_tariff_from_kraken()
        self.assertEqual(info["tariff_key"], octopus_api.TARIFF_FLUX)

    def test_nothing_that_classifies_is_no_answer_not_unknown(self):
        self._answer(_agreement(EXPORT_MPAN, FLUX_EXPORT))
        self.assertIsNone(self._api()._detect_tariff_from_kraken())
        self.assertIsNone(self._api(mpan="")._detect_tariff_from_kraken())
        self._answer(_agreement(OTHER_MPAN, "E-1R-AGILE-24-10-01-F"))
        self.assertIsNone(self._api()._detect_tariff_from_kraken())
        self._answer()
        self.assertIsNone(self._api()._detect_tariff_from_kraken())

    def test_an_agreement_with_no_meter_in_the_reply_is_judged_on_its_code(self):
        """No meter number is not ANOTHER meter. It still has to classify."""
        self._answer(_agreement(None, FLUX_EXPORT), _agreement(None, FLUX_IMPORT))
        info = self._api()._detect_tariff_from_kraken()
        self.assertEqual(info["tariff_code"], FLUX_IMPORT)

    def test_import_first_still_works(self):
        self._answer(_agreement(OUR_MPAN, FLUX_IMPORT),
                     _agreement(EXPORT_MPAN, FLUX_EXPORT))
        info = self._api()._detect_tariff_from_kraken()
        self.assertEqual(info["tariff_key"], octopus_api.TARIFF_FLUX)

    def test_the_query_asks_for_the_meter_and_keeps_the_jwt_header(self):
        self._answer(_agreement(OUR_MPAN, FLUX_IMPORT))
        self._api()._detect_tariff_from_kraken()
        args, kwargs = octopus_api.requests.post.call_args
        self.assertEqual(args[0], octopus_api.KRAKEN_GRAPHQL)
        body = json.loads(kwargs["data"].decode())
        self.assertIn("meterPoint", body["query"])
        self.assertIn("mpan", body["query"])
        self.assertEqual(kwargs["headers"]["Authorization"], "JWT tok")

    def test_a_good_tariff_already_held_is_not_overwritten_with_unknown(self):
        """Through get_current_tariff: the account endpoint is down and Kraken
        lists only the export agreement. The last good answer stands."""
        api = self._api()
        api._detect_tariff_from_account = MagicMock(return_value=None)
        good = {"tariff_key": octopus_api.TARIFF_FLUX, "tariff_code": FLUX_IMPORT,
                "product_code": "FLUX-IMPORT-23-02-14", "display_name": "Flux"}
        api._tariff_cache    = dict(good)
        api._tariff_cache_at = 0.0
        self._answer(_agreement(EXPORT_MPAN, FLUX_EXPORT))
        self.assertEqual(api.get_current_tariff(force=True), good)
        self.assertEqual(api._tariff_cache, good)


# ================================================================
# Finding 11 - the settings dialog refuses numbers that cannot be right
# ================================================================

SOC_FIELDS = ("winterBufferPct", "batteryHealthCutoff", "powerCutLockoutSocFloor",
              "powerCutLockoutMinSocPct", "solarOverflowTargetSoc",
              "solarOverflowMinEndSoc", "solarOverflowBankFirstSoc",
              "solarOverflowShadowTargetSoc", "stormExportReleasePct",
              "fluxReservePct")


def _config_defaults():
    """Every field id in PluginConfig.xml with its shipped default."""
    import xml.etree.ElementTree as ET
    here = os.path.dirname(os.path.abspath(plugin.__file__))
    root = ET.parse(os.path.join(here, "PluginConfig.xml")).getroot()
    return {f.get("id"): (f.get("defaultValue") or "") for f in root.iter("Field")
            if f.get("id") and f.get("type") in ("textfield", "menu", "checkbox")}


class TestTheDialogRefusesNumbersThatCannotBeRight(unittest.TestCase):
    """The save-time check covered five fields. An efficiency typed as 0.94 (a
    fraction, not a percentage), a 40 kW export limit on a 10 kW inverter or a
    150% reserve was saved and then used: _as_float only catches text that is
    not a number at all."""

    def _check(self, **values):
        return _mk().validatePrefsConfigUi(dict(values))

    def _refused(self, field, value, **others):
        result = self._check(**dict(others, **{field: value}))
        self.assertFalse(result[0], f"{field}={value!r} was accepted")
        self.assertIn(field, result[2], f"{field}={value!r}: {dict(result[2])}")
        self.assertEqual(len(result[2]), 1, dict(result[2]))
        text = result[2][field]
        self.assertTrue(text and text[0].isupper() and text.endswith("."), text)
        return text

    def _accepted(self, field, value, **others):
        result = self._check(**dict(others, **{field: value}))
        self.assertTrue(result[0], f"{field}={value!r} was refused: "
                                   f"{dict(result[2]) if len(result) > 2 else ''}")

    def test_efficiency_is_a_percentage_between_50_and_100(self):
        for bad in ("0", "0.94", "49.9", "100.1", "940", "-94", "ninety", "nan", "inf"):
            with self.subTest(value=bad):
                self._refused("batteryEfficiency", bad)
        for good in ("50", "94", " 94 ", "97.5", "100", ""):
            with self.subTest(value=good):
                self._accepted("batteryEfficiency", good)

    def test_the_export_limit_cannot_be_over_the_inverter(self):
        for bad in ("0", "0.4", "10.1", "40", "-4", "four", "nan"):
            with self.subTest(value=bad):
                self._refused("maxExportKw", bad, inverterMaxKw="10.0")
        for good in ("0.5", "3.68", "4.0", "10", "10.0", ""):
            with self.subTest(value=good):
                self._accepted("maxExportKw", good, inverterMaxKw="10.0")
        text = self._refused("maxExportKw", "40", inverterMaxKw="10.0")
        self.assertIn("10", text)

    def test_with_no_inverter_rating_the_export_limit_is_held_to_100(self):
        for others in ({}, {"inverterMaxKw": ""}):
            with self.subTest(others=others):
                self._accepted("maxExportKw", "40", **others)
                self._refused("maxExportKw", "100.5", **others)
                self._refused("maxExportKw", "0.2", **others)

    def test_a_bad_inverter_rating_is_reported_once_and_not_as_an_export_fault(self):
        result = self._check(inverterMaxKw="ten", maxExportKw="4.0")
        self.assertFalse(result[0])
        self.assertEqual(list(result[2].keys()), ["inverterMaxKw"])

    def test_the_site_import_limit_is_between_1_and_100_kw(self):
        for bad in ("0", "0.5", "100.5", "16000", "-10", "lots", "nan"):
            with self.subTest(value=bad):
                self._refused("fluxSiteImportLimitKw", bad)
        for good in ("1", "10.0", "16", "100", ""):
            with self.subTest(value=good):
                self._accepted("fluxSiteImportLimitKw", good)

    def test_every_percentage_of_charge_is_between_0_and_100(self):
        for field in SOC_FIELDS:
            for bad in ("-1", "100.5", "150", "full", "nan"):
                with self.subTest(field=field, value=bad):
                    self._refused(field, bad)
            for good in ("0", "20", "99.5", "100", ""):
                with self.subTest(field=field, value=good):
                    self._accepted(field, good)

    def test_the_summer_buffer_keeps_its_floor_and_gains_a_ceiling(self):
        self.assertIn("15", self._refused("dawnSocTarget", "14"))
        self._refused("dawnSocTarget", "101")
        self._refused("dawnSocTarget", "nan")
        self._refused("dawnSocTarget", "plenty")
        for good in ("15", "40", "100", ""):
            self._accepted("dawnSocTarget", good)

    def test_the_checked_fields_are_real_fields_of_the_dialog(self):
        ids = set(_config_defaults())
        for field in SOC_FIELDS + ("batteryEfficiency", "maxExportKw",
                                   "fluxSiteImportLimitKw", "dawnSocTarget",
                                   "inverterMaxKw"):
            self.assertIn(field, ids)
        self.assertEqual({f for f, _lo, _hi, _msg in plugin.PREF_RANGE_CHECKS} - ids,
                         set())

    def test_the_shipped_defaults_pass(self):
        result = self._check(**_config_defaults())
        self.assertTrue(result[0], dict(result[2]) if len(result) > 2 else "")

    def test_everything_blank_or_absent_passes(self):
        self.assertTrue(self._check()[0])
        self.assertTrue(self._check(**{k: "" for k in _config_defaults()})[0])

    def test_numbers_that_were_never_through_the_dialog_pass_as_numbers(self):
        """A never-saved install keeps the defaults' own types, not strings."""
        self.assertTrue(self._check(batteryEfficiency=94, maxExportKw=4.0,
                                    inverterMaxKw=10, fluxReservePct=20,
                                    fluxSiteImportLimitKw=16, dawnSocTarget=15,
                                    winterBufferPct=20.0)[0])

    def test_several_faults_are_all_reported_at_once(self):
        result = self._check(batteryEfficiency="0.94", maxExportKw="40",
                             inverterMaxKw="10", fluxReservePct="150")
        self.assertFalse(result[0])
        self.assertEqual(set(result[2].keys()),
                         {"batteryEfficiency", "maxExportKw", "fluxReservePct"})


if __name__ == "__main__":
    unittest.main()
