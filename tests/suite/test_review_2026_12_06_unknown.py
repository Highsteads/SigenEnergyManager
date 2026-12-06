#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_review_2026_12_06_unknown.py
# Description: Pins batch C of the 06-12-2026 deep review: an unknown reading is not
#              zero, and the low-severity control faults. Findings 29-33, 35, 42-46,
#              54, 65, 72, 73, 84 and 120-125, the two "uncertain" items, and the five
#              points carried over from the audit of batch A (a to e).
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.0

import json
import os
import sys
import threading
import _tmpdirs
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))

import test_plugin_daily_energy as DE          # noqa: E402  (the repo's own plugin factory)
import test_flux_supervisor as FS              # noqa: E402  (its pinned-clock supervisor harness)
import test_cheap_window_minimum as CW         # noqa: E402  (its site-headroom plugin)
import test_plugin as TP                       # noqa: E402  (its VPP harnesses)
import test_review_2026_12_06_decisions as RA  # noqa: E402  (batch A's snapshot helpers)
import test_concurrency as TC                 # noqa: E402  (its dashboard-ready plugin)
import test_free_hour_plugin as FHP            # noqa: E402  (its free-hour plugin and events)
import plugin                                  # noqa: E402
import sigenergy_modbus as sm                  # noqa: E402
import daily_energy as de                      # noqa: E402
import free_hour_credits as fh                 # noqa: E402
import vpp_ledger                              # noqa: E402
from battery_manager import (                  # noqa: E402
    ACTION_START_IMPORT, BatteryManager, TariffData, TARIFF_GO)

LONDON = ZoneInfo("Europe/London")
CAP    = 35.04
_local = RA._local
_snap  = RA._snap


def _mk():
    p = DE._mk(_tmpdirs.mkdtemp())
    p.debug = False
    return p


def _lines(mock_logger, level):
    """Every message the plugin logged at `level` through its own logger."""
    return [str(c.args[0]) for c in getattr(mock_logger, level).call_args_list]


def _logged(logged, level=None):
    """Messages captured from plugin.log(), optionally only one level."""
    return [m for m, lv in logged if level is None or lv == level]


class _LogCapture:
    """Patch plugin.log and plugin.vpp_log and keep what they were given."""

    def __enter__(self):
        self.lines = []

        def _log(message, level="INFO", *a, **k):
            self.lines.append((str(message), str(level).upper()))

        self._patches = [patch.object(plugin, "log", side_effect=_log),
                         patch.object(plugin, "vpp_log", side_effect=_log)]
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self._patches:
            p.stop()
        return False

    def text(self, level=None):
        return _logged(self.lines, level)


# ================================================================
# Finding 29 - energy under the discharge reserve is not there to be used
# ================================================================

class TestEnergyUnderTheReserveIsNotCountedAsAvailable(unittest.TestCase):

    NOW  = _local(2026, 12, 8, 3)                       # Tuesday, 03:00
    DAWN = datetime(2026, 12, 8, 8, tzinfo=LONDON)

    def setUp(self):
        self.bm = BatteryManager()

    def test_a_dawn_projection_above_the_reserve_spends_only_what_is_above_it(self):
        # 60% is 21.02 kWh; five hours at 0.6 leaves 18.02 at dawn. With a 15%
        # reserve (5.26 kWh) the house can draw 12.77 of that, so with 2 kWh of sun
        # a 22 kWh Tuesday is 7.23 kWh short. It used to read 1.98.
        snap = _snap(self.NOW, self.DAWN, soc=60.0, today_kwh=2.0, tomorrow_kwh=40.0,
                     forecast_date="2026-12-08", reserve_floor_pct=15.0)
        bal = self.bm._calculate_24h_balance(snap)
        self.assertAlmostEqual(bal.battery_at_dawn_kwh, 18.02, places=1)   # the clamp is untouched
        self.assertAlmostEqual(bal.available_tomorrow_kwh, 18.02 - 0.15 * CAP + 2.0, places=1)
        self.assertAlmostEqual(bal.import_kwh, 22.0 - (18.02 - 0.15 * CAP + 2.0), places=1)
        self.assertTrue(bal.import_needed)

    def test_a_dawn_projection_under_the_reserve_offers_nothing(self):
        # Friday 22:00, 30%: 4.51 kWh at dawn, all of it under the 5.26 kWh reserve.
        now  = _local(2026, 12, 11, 22)
        dawn = datetime(2026, 12, 12, 8, tzinfo=LONDON)
        snap = _snap(now, dawn, today_kwh=40.0, tomorrow_kwh=2.0,
                     forecast_date="2026-12-11", reserve_floor_pct=15.0)
        bal = self.bm._calculate_24h_balance(snap)
        self.assertAlmostEqual(bal.available_tomorrow_kwh, 2.0, places=2)
        self.assertAlmostEqual(bal.import_kwh, 30.0 - 2.0, places=1)       # Saturday's need

    def test_the_charge_target_carries_the_reserve_once_not_twice(self):
        """The fallback cheap-window charge takes the HIGHEST of its wants, and the
        household want is SOC + shortfall + 2%: the reserve is inside the shortfall
        and must not be added again on top."""
        snap = _snap(self.NOW, self.DAWN, soc=60.0, today_kwh=2.0, tomorrow_kwh=40.0,
                     forecast_date="2026-12-08", reserve_floor_pct=15.0)
        d = self.bm.evaluate(snap)
        self.assertEqual(d.action, ACTION_START_IMPORT)
        short = 22.0 - (18.02 - 0.15 * CAP + 2.0)
        self.assertAlmostEqual(d.target_soc_pct, 60.0 + short / CAP * 100.0 + 2.0, delta=0.3)


# ================================================================
# Batch C audit, C2 - a dawn projection under the reserve, and the charge bought
# ================================================================

class TestTheChargeCarriesWhatTheHouseTakesBackBeforeDawn(unittest.TestCase):
    """What is bought tonight is sized so that, at dawn, what sits above the reserve
    plus the day's sun equals the day's need. That is the rule on every ordinary
    night, when the dawn projection is above the reserve. When the projection ran
    UNDER the reserve the charge came out smaller than the rule asks, by exactly
    the amount under, and the answer changed with the SOC it was asked at.

    The worked case, every term (the fixture: a 35.04 kWh battery, the house on a
    flat 0.6 kWh an hour, a 15% reserve, charging loss left out of the battery-side
    sums):

      now                      Tuesday 8 December 2026, 2:00am; dawn at 8:00am
      SOC now                  19% of 35.04            =  6.658 kWh
      reserve                  15% of 35.04            =  5.256 kWh
      above the reserve now    6.658 - 5.256           =  1.402 kWh
      house, 2am to dawn       6 hours at 0.6          =  3.600 kWh
      projection at dawn       6.658 - 3.600           =  3.058 kWh
      under the reserve by     5.256 - 3.058           =  2.198 kWh
      Tuesday's need           the weekday figure      = 22.000 kWh
      Tuesday's sun            the forecast            =  2.000 kWh

    With nothing bought the battery does not go to 3.058 kWh: it stops at the
    reserve and the grid carries the house for the last 2.198 kWh. So the day
    starts with nothing above the reserve and has its 2.0 kWh of sun:

      available for the day    0 + 2.000               =  2.000 kWh
      the day is short by      22.000 - 2.000          = 20.000 kWh   (unchanged)

    A charge bought now is in the battery while the house is still drawing on it,
    so the house takes those 2.198 kWh out of the CHARGE instead of from the grid:

      taken back before dawn                           =  2.198 kWh
      to buy                   20.000 + 2.198          = 22.198 kWh
      level to charge to       6.658 + 22.198          = 28.856 kWh = 82.35%
      with the 2% buffer                               = 84.4%

    Check at dawn: 28.856 - 3.600 = 25.256 kWh, which is 20.000 above the reserve;
    with 2.000 of sun that is 22.000, Tuesday's need. A night that starts at 30%
    or 40% is charged to the same 84.4%.

    Before: 6.658 + 20.000 = 26.658 kWh = 76.08%, 78.1% with the buffer, which is
    17.802 above the reserve at dawn and 2.198 short of the rule. Asked again once
    2.198 kWh had gone in (25.3%), the same code said 84.4%. The cheap-window
    charge asks every tick and its level only rises, so with 5 kW going in it went
    78.1, 80.5, 82.8, 83.5 over the first half hour, with a cutoff write and a log
    line at each step, and ended within a point of where this starts.

    Why the rule is not tightened instead. The day's need is the whole calendar
    day's figure, so it still holds the hours before dawn (midnight to 8am here,
    4.8 kWh at this rate) that the projection has already taken off the battery.
    That is a margin the rule has on every night, kept on purpose; it is not this
    fault, and taking it out would cut every night's charge, not only this one.
    """

    NOW  = _local(2026, 12, 8, 2)                       # Tuesday, 02:00
    DAWN = datetime(2026, 12, 8, 8, tzinfo=LONDON)

    def setUp(self):
        self.bm = BatteryManager()

    def _snapshot(self, soc, sun=2.0, now=None):
        return _snap(now or self.NOW, self.DAWN, soc=soc, today_kwh=sun, tomorrow_kwh=40.0,
                     forecast_date="2026-12-08", reserve_floor_pct=15.0)

    def test_the_days_shortfall_is_still_twenty(self):
        """What the day lacks does not change: nothing under the reserve is counted
        as there, and nothing under it is charged to the day either."""
        bal = self.bm._calculate_24h_balance(self._snapshot(19.0))
        self.assertAlmostEqual(bal.battery_at_dawn_kwh, 3.06, places=2)
        self.assertAlmostEqual(bal.available_tomorrow_kwh, 2.0, places=2)
        self.assertAlmostEqual(bal.import_kwh, 20.0, places=2)
        self.assertTrue(bal.import_needed)

    def test_the_balance_says_how_much_of_a_charge_the_house_takes_back(self):
        bal = self.bm._calculate_24h_balance(self._snapshot(19.0))
        self.assertAlmostEqual(bal.drawn_before_dawn_kwh, 0.15 * CAP - (0.19 * CAP - 3.6),
                               places=2)                                   # 2.198

    def test_the_charge_is_the_shortfall_and_what_is_taken_back(self):
        d = self.bm.evaluate(self._snapshot(19.0))
        self.assertEqual(d.action, ACTION_START_IMPORT)
        level_kwh = 0.19 * CAP + 20.0 + (0.15 * CAP - (0.19 * CAP - 3.6))  # 28.856
        self.assertAlmostEqual(d.target_soc_pct, level_kwh / CAP * 100.0 + 2.0, delta=0.15)
        self.assertAlmostEqual(d.target_soc_pct, 84.4, delta=0.15)
        # At dawn: what is above the reserve, with the sun, is the day's need.
        at_dawn = (d.target_soc_pct - 2.0) / 100.0 * CAP - 3.6
        self.assertAlmostEqual(at_dawn - 0.15 * CAP + 2.0, 22.0, delta=0.1)

    def test_the_level_is_the_same_whatever_the_soc_it_is_asked_at(self):
        """19% and 22% project under the reserve at dawn; 30% and 40% do not."""
        levels = [self.bm.evaluate(self._snapshot(soc)).target_soc_pct
                  for soc in (19.0, 22.0, 30.0, 40.0)]
        for level in levels:
            self.assertAlmostEqual(level, levels[-1], delta=0.15, msg=str(levels))

    def test_a_battery_under_the_reserve_is_brought_up_to_it_as_well(self):
        """At 10% (3.504 kWh) the charge has 1.752 kWh to put back under the reserve
        before any of it is above; the level wanted is the same 84.4%."""
        bal = self.bm._calculate_24h_balance(self._snapshot(10.0))
        self.assertAlmostEqual(bal.drawn_before_dawn_kwh, 0.15 * CAP - (0.10 * CAP - 3.6),
                               places=2)                                   # 5.352
        self.assertAlmostEqual(self.bm.evaluate(self._snapshot(10.0)).target_soc_pct,
                               84.4, delta=0.15)

    def test_a_projection_above_the_reserve_takes_nothing_back(self):
        bal = self.bm._calculate_24h_balance(self._snapshot(60.0))
        self.assertEqual(bal.drawn_before_dawn_kwh, 0.0)

    def test_a_day_that_is_not_short_buys_nothing_for_it(self):
        """Under the reserve at dawn, but the day has 40 kWh of sun for a 22 kWh
        need. The grid carries the house to dawn as it would anyway; buying a
        charge for the house to take straight back out would only add the loss."""
        snap = self._snapshot(19.0, sun=40.0)
        bal  = self.bm._calculate_24h_balance(snap)
        self.assertFalse(bal.import_needed)
        self.assertEqual(bal.import_kwh, 0.0)
        d = self.bm.evaluate(snap)
        self.assertNotIn("short", d.reason)
        self.assertLess(d.target_soc_pct, 30.0, d.reason)   # the minimum or the reserve only

    def test_a_small_shortfall_does_not_become_an_import_because_of_it(self):
        """The sun leaves the day 0.2 kWh short: under the size worth starting an
        import for. What the house would take back is not a shortfall and must not
        lift it over that size."""
        snap = self._snapshot(19.0, sun=21.8)
        bal  = self.bm._calculate_24h_balance(snap)
        self.assertAlmostEqual(bal.import_kwh, 0.2, places=2)
        self.assertFalse(bal.import_needed)

    def test_the_reason_says_why_the_charge_is_more_than_the_shortfall(self):
        low = self.bm.evaluate(self._snapshot(19.0)).reason
        self.assertIn("21 kWh short, and about 2 kWh more that the house will use "
                      "before sunrise", low)
        self.assertNotIn("before sunrise", self.bm.evaluate(self._snapshot(60.0)).reason)

    def test_the_level_never_passes_98(self):
        """A 30 kWh Saturday on no sun: 5.256 + 3.6 + 30 is over the battery."""
        now  = _local(2026, 12, 12, 2)
        dawn = datetime(2026, 12, 12, 8, tzinfo=LONDON)
        snap = _snap(now, dawn, soc=19.0, today_kwh=0.0, tomorrow_kwh=0.0,
                     forecast_date="2026-12-12", reserve_floor_pct=15.0)
        self.assertEqual(self.bm.evaluate(snap).target_soc_pct, 98.0)


# ================================================================
# Finding 30 - the dawn used when no dawn time is known
# ================================================================

class TestTheFallbackDawnIsTheNextSevenOClockLondon(unittest.TestCase):

    def setUp(self):
        self.bm = BatteryManager()

    def _bal(self, now):
        snap = _snap(now, datetime(2026, 12, 8, 8, tzinfo=LONDON), today_kwh=5.0,
                     tomorrow_kwh=5.0, dawn_times={})
        return self.bm._calculate_24h_balance(snap)

    def test_at_3am_the_dawn_is_this_morning_not_tomorrow_morning(self):
        bal = self._bal(_local(2026, 12, 8, 3))
        self.assertEqual(bal.dawn_dt.astimezone(LONDON),
                         datetime(2026, 12, 8, 7, tzinfo=LONDON))
        self.assertAlmostEqual(bal.hours_to_dawn, 4.0, places=1)           # it read 28
        self.assertTrue(bal.refill_is_today)
        # Four hours at 0.6 kWh, not a day and more of it.
        self.assertAlmostEqual(bal.battery_at_dawn_kwh, 0.30 * CAP - 2.4, places=1)

    def test_after_seven_it_is_tomorrow_morning(self):
        bal = self._bal(_local(2026, 12, 8, 12))
        self.assertEqual(bal.dawn_dt.astimezone(LONDON),
                         datetime(2026, 12, 9, 7, tzinfo=LONDON))

    def test_in_summer_time_it_is_seven_on_the_london_clock(self):
        # 16 June, 00:30 BST is 23:30 UTC on the 15th. 07:00 BST is 06:00 UTC.
        bal = self._bal(_local(2026, 6, 16, 0, 30))
        self.assertEqual(bal.dawn_dt.astimezone(timezone.utc),
                         datetime(2026, 6, 16, 6, tzinfo=timezone.utc))
        self.assertAlmostEqual(bal.hours_to_dawn, 6.5, places=1)


# ================================================================
# Batch A, point a - the reason names the day in view
# ================================================================

class TestTheReasonNamesTheDayInView(unittest.TestCase):

    def setUp(self):
        self.bm = BatteryManager()

    @staticmethod
    def _go():
        return TariffData(tariff_key=TARIFF_GO, today_rate_p=25.0, cheap_start="00:30",
                          cheap_end="05:30", cheap_rate_p=8.5, day_rate_p=25.0)

    def test_after_midnight_a_shortfall_is_todays(self):
        now  = _local(2026, 12, 8, 3)
        snap = _snap(now, datetime(2026, 12, 8, 8, tzinfo=LONDON), today_kwh=2.0,
                     tomorrow_kwh=40.0, forecast_date="2026-12-08", tariff=self._go())
        d = self.bm.evaluate(snap)
        self.assertEqual(d.action, ACTION_START_IMPORT)
        self.assertIn("Today is short by about", d.reason)
        self.assertNotIn("omorrow", d.reason)

    def test_before_midnight_it_is_still_tomorrows(self):
        now  = _local(2026, 12, 7, 22)
        snap = _snap(now, datetime(2026, 12, 8, 8, tzinfo=LONDON), today_kwh=40.0,
                     tomorrow_kwh=2.0, forecast_date="2026-12-07", tariff=self._go())
        d = self.bm.evaluate(snap)
        self.assertIn("Tomorrow is short by about", d.reason)

    def test_an_unknown_day_after_midnight_is_today(self):
        now  = _local(2026, 12, 8, 3)
        snap = _snap(now, datetime(2026, 12, 8, 8, tzinfo=LONDON), soc=80.0,
                     forecast_valid=False, tariff=self._go())
        d = self.bm.evaluate(snap)
        self.assertIn("Today cannot be judged", d.reason)
        self.assertIn("nothing is bought for today beyond the reserve", d.reason)
        self.assertNotIn("omorrow", d.reason)

    def test_a_covered_day_after_midnight_is_today(self):
        now  = _local(2026, 12, 8, 3)
        snap = _snap(now, datetime(2026, 12, 8, 8, tzinfo=LONDON), soc=80.0,
                     today_kwh=40.0, tomorrow_kwh=2.0, forecast_date="2026-12-08",
                     tariff=self._go())
        d = self.bm.evaluate(snap)
        self.assertIn("today: ", d.reason)
        self.assertNotIn("omorrow", d.reason)
        self.assertIn("today need", dict(d.audit_trail)["BALANCE"])


# ================================================================
# Batch A, point b - a partial forecast beside the weekly mean
# ================================================================

class TestAPartialForecastIsSetBesideTheWeeklyMean(unittest.TestCase):

    NOW  = _local(2026, 12, 8, 3)
    DAWN = datetime(2026, 12, 8, 8, tzinfo=LONDON)

    def _bal(self, partial_kwh, ok, total, mean=20.0):
        snap = _snap(self.NOW, self.DAWN, today_kwh=partial_kwh, tomorrow_kwh=1.0,
                     forecast_date="2026-12-08", forecast_valid=False,
                     recent_pv_mean_kwh=mean, forecast_arrays_ok=ok,
                     forecast_arrays_total=total)
        return BatteryManager()._calculate_24h_balance(snap)

    def test_a_dull_partial_day_beats_a_sunny_weeks_mean(self):
        # Two arrays of four saw 3 kWh: about 6 for the whole roof, not the 20 the
        # last week averaged.
        bal = self._bal(3.0, 2, 4)
        self.assertEqual(bal.solar_basis, "average")
        self.assertAlmostEqual(bal.solar_used_kwh, 6.0)

    def test_a_bright_partial_day_does_not_raise_the_mean(self):
        self.assertAlmostEqual(self._bal(15.0, 2, 4).solar_used_kwh, 20.0)

    def test_no_array_at_all_keeps_the_mean(self):
        self.assertAlmostEqual(self._bal(0.0, 0, 4).solar_used_kwh, 20.0)

    def test_a_forecast_that_is_not_partial_keeps_the_mean(self):
        self.assertAlmostEqual(self._bal(3.0, None, None).solar_used_kwh, 20.0)
        self.assertAlmostEqual(self._bal(3.0, 4, 4).solar_used_kwh, 20.0)

    def test_no_mean_is_still_unknown_whatever_the_partial_says(self):
        bal = self._bal(3.0, 2, 4, mean=None)
        self.assertEqual(bal.solar_basis, "unknown")
        self.assertFalse(bal.import_needed)

    def test_the_plugin_reads_the_array_count_only_from_a_partial_forecast(self):
        p = _mk()
        p.latest_forecast_data = {"forecastStatus": "Partial 2/4", "arrays_ok": 2,
                                  "arrays_total": 4}
        self.assertEqual(p._partial_forecast_arrays(), (2, 4))
        p.latest_forecast_data = {"forecastStatus": "OK", "arrays_ok": 4, "arrays_total": 4}
        self.assertEqual(p._partial_forecast_arrays(), (None, None))
        p.latest_forecast_data = {"forecastStatus": "Partial 2/4"}       # no counts
        self.assertEqual(p._partial_forecast_arrays(), (None, None))
        p.latest_forecast_data = {}
        self.assertEqual(p._partial_forecast_arrays(), (None, None))

    def test_the_snapshot_carries_the_array_count(self):
        today = plugin._local_today_str()
        fc = {"forecastDate": today, "forecastStatus": "Partial 3/4", "arrays_ok": 3,
              "arrays_total": 4, "correctedTodayKwh": 4.0, "correctedTomorrowKwh": 6.0,
              "_hourly_p50_today": {today + " 12:00:00": 900},
              "_hourly_p50_tomorrow": {"x": 1}}
        snap = RA.TestTheSnapshotCarriesTheForecastVerdict()._snapshot(fc)
        self.assertFalse(snap.forecast_valid)
        self.assertEqual((snap.forecast_arrays_ok, snap.forecast_arrays_total), (3, 4))


# ================================================================
# Batch A, point e - the weekly mean read before yesterday was written
# ================================================================

class TestTheWeeklyMeanWaitsForYesterday(unittest.TestCase):

    TODAY = "2026-12-08"

    def setUp(self):
        self.dd = _tmpdirs.mkdtemp()
        self.p  = DE._mk(self.dd)

    def _history(self, rows):
        with open(os.path.join(self.dd, "daily_history.json"), "w", encoding="utf-8") as f:
            json.dump([{"date": d, "pv_kwh": pv, **extra} for d, pv, extra in rows], f)

    WEEK = [("2026-12-03", 4.0, {}), ("2026-12-04", 4.0, {}), ("2026-12-05", 4.0, {}),
            ("2026-12-06", 4.0, {})]

    def test_a_first_read_before_the_midnight_write_is_asked_again(self):
        self._history(self.WEEK)                                   # the 7th not written yet
        with patch.object(plugin, "_local_today_str", return_value=self.TODAY):
            self.assertAlmostEqual(self.p._recent_pv_mean_kwh(), 4.0)
            self._history(self.WEEK + [("2026-12-07", 14.0, {})])  # the midnight task lands
            self.assertAlmostEqual(self.p._recent_pv_mean_kwh(), 4.0)   # not on every call
            self.p.store["recent_pv_mean_at"] -= self.p.RECENT_PV_YESTERDAY_RETRY_S + 1
            self.assertAlmostEqual(self.p._recent_pv_mean_kwh(), 6.0)   # yesterday is in it

    def test_once_yesterday_is_in_it_the_answer_stands_for_the_day(self):
        self._history(self.WEEK + [("2026-12-07", 14.0, {})])
        with patch.object(plugin, "_local_today_str", return_value=self.TODAY):
            self.assertAlmostEqual(self.p._recent_pv_mean_kwh(), 6.0)
            self.p.store["recent_pv_mean_at"] -= 86400
            os.remove(os.path.join(self.dd, "daily_history.json"))
            self.assertAlmostEqual(self.p._recent_pv_mean_kwh(), 6.0)

    def test_a_partial_yesterday_settles_it_without_being_counted(self):
        self._history(self.WEEK + [("2026-12-07", 99.0, {"energy_partial": True})])
        with patch.object(plugin, "_local_today_str", return_value=self.TODAY):
            self.assertAlmostEqual(self.p._recent_pv_mean_kwh(), 4.0)
            self.p.store["recent_pv_mean_at"] -= 86400
            os.remove(os.path.join(self.dd, "daily_history.json"))
            self.assertAlmostEqual(self.p._recent_pv_mean_kwh(), 4.0)   # not waited for


# ================================================================
# Finding 31 - a 0 W charge limit is a rate, not a missing one
# ================================================================

class TestAZeroWattChargeLimitIsKept(unittest.TestCase):

    def _site(self, home_w):
        p = CW._mk_site(home_w=home_w)
        p.modbus.read_ems_mode.return_value         = 0x04
        p.modbus.read_discharge_limit.return_value  = 0
        p.modbus.read_discharge_cutoff.return_value = None
        p.modbus.read_charge_cutoff.return_value    = None
        p.modbus.read_backup_soc.return_value       = None
        p.modbus.read_grid_import_limit.return_value = None
        p.modbus.read_remote_ems_enabled.return_value = True
        return p

    def _verify(self, p):
        with patch.object(p, "_driven_export_owns_registers", return_value=False), \
                patch.object(p, "_flux_armed", return_value=False), \
                patch.object(p, "_owns_backup_reserve", return_value=False), \
                patch.object(plugin, "log"):
            p._verify_ems_registers()

    def test_no_headroom_is_zero_watts_and_the_verify_pass_leaves_it(self):
        # The house is drawing the whole 16 kW the site may import.
        p = self._site(home_w=16500.0)
        self.assertEqual(p._cheap_window_charge_w(10000), 0)
        p.store.update(import_active=True, cheap_window_import_active=True,
                       import_power_w=0, import_target_soc=50.0)
        p.modbus.read_charge_limit.return_value = 0            # what the import wrote
        self._verify(p)
        p.modbus.set_charge_limit.assert_not_called()          # it wrote 10000

    def test_a_limit_that_drifted_up_is_put_back_to_zero_not_to_the_maximum(self):
        p = self._site(home_w=16500.0)
        p.store.update(import_active=True, cheap_window_import_active=True,
                       import_power_w=0, import_target_soc=50.0)
        p.modbus.read_charge_limit.return_value = 10000
        self._verify(p)
        p.modbus.set_charge_limit.assert_called_once_with(0)

    def test_an_import_with_no_stored_rate_still_gets_the_inverter_rating(self):
        p = self._site(home_w=500.0)
        p.store.update(import_active=True, import_target_soc=50.0)
        p.store.pop("import_power_w", None)
        p.modbus.read_charge_limit.return_value = 2000
        self._verify(p)
        p.modbus.set_charge_limit.assert_called_once_with(10000)


# ================================================================
# Finding 32 - a scheduled import that will not start
# ================================================================

class TestAScheduledImportThatWillNotStart(unittest.TestCase):

    def _p(self, connected=True, takes=True):
        p = _mk()
        p.modbus = MagicMock()
        p.modbus.connected = connected
        p.modbus.force_charge.return_value = takes
        p.pluginPrefs["inverterMaxKw"] = "10.0"
        p.store.update({"import_scheduled_time": datetime.now(timezone.utc) - timedelta(minutes=1),
                        "import_target_soc": 40.0, "manager_paused": False,
                        "vpp_state": plugin.VPP_IDLE, "import_active": False,
                        "export_active": False, "had_import_today": False})
        p.flux_executor = None
        p._flux_preempt = MagicMock(return_value=True)
        p._flux_owns_cheap_window = MagicMock(return_value=False)
        p._scheduled_import_missed_its_window = MagicMock(return_value=False)
        p._import_window_end_utc = MagicMock(return_value=None)
        p._note_day_rate_import  = MagicMock()
        p._set_import_cutoff     = MagicMock()
        p._trigger_event         = MagicMock()
        return p

    def test_with_the_link_down_it_waits_and_says_so_once(self):
        p = self._p(connected=False)
        with _LogCapture() as cap:
            for _ in range(6):                                  # a minute of ticks
                p._check_scheduled_import_impl()
        p.modbus.force_charge.assert_not_called()
        p._flux_preempt.assert_not_called()                     # Flux is left alone
        self.assertIsNotNone(p.store["import_scheduled_time"])  # still armed
        said = [m for m in cap.text() if "not answering" in m]
        self.assertEqual(len(said), 1, cap.text())
        self.assertEqual(cap.text("WARNING"), said)
        self.assertFalse(any("starting import" in m for m in cap.text()))
        # The link returns: it fires as it always did.
        p.modbus.connected = True
        with _LogCapture() as cap:
            p._check_scheduled_import_impl()
        p.modbus.force_charge.assert_called_once()
        self.assertTrue(p.store["import_active"])
        self.assertIsNone(p.store["import_scheduled_time"])

    def test_a_refused_charge_is_tried_once_a_minute_not_every_tick(self):
        p = self._p(takes=False)
        with _LogCapture() as cap:
            for _ in range(6):
                p._check_scheduled_import_impl()
        self.assertEqual(p.modbus.force_charge.call_count, 1)
        self.assertEqual(p._flux_preempt.call_count, 1)
        self.assertEqual(sum("starting import" in m for m in cap.text()), 1)
        self.assertEqual(len(cap.text("WARNING")), 1, cap.text())
        self.assertIn("once a minute", cap.text("WARNING")[0])
        self.assertIsNotNone(p.store["import_scheduled_time"])
        # A minute on it is sent again, quietly, and Flux is not stood down again
        # because it has not taken the inverter back.
        p.store["import_scheduled_retry_at"] -= p.SCHEDULED_IMPORT_RETRY_S + 1
        with _LogCapture() as cap:
            p._check_scheduled_import_impl()
        self.assertEqual(p.modbus.force_charge.call_count, 2)
        self.assertEqual(p._flux_preempt.call_count, 1)
        self.assertEqual(cap.text(), [])

    def test_flux_is_stood_down_again_only_if_it_took_the_inverter_back(self):
        p = self._p(takes=False)
        with _LogCapture():
            p._check_scheduled_import_impl()
        p.flux_executor = MagicMock()
        p.flux_executor.owns_control = True
        p.store["import_scheduled_retry_at"] = 0.0
        with _LogCapture():
            p._check_scheduled_import_impl()
        self.assertEqual(p._flux_preempt.call_count, 2)

    def test_the_retry_that_lands_starts_the_import_and_forgets_the_attempts(self):
        p = self._p(takes=False)
        with _LogCapture():
            p._check_scheduled_import_impl()
            p.modbus.force_charge.return_value = True
            p.store["import_scheduled_retry_at"] = 0.0
            p._check_scheduled_import_impl()
        self.assertTrue(p.store["import_active"])
        self.assertIsNone(p.store["import_scheduled_time"])
        self.assertEqual(p.store["import_scheduled_retry_at"], 0.0)
        self.assertIsNone(p.store["import_scheduled_fire_logged"])

    def test_a_fired_import_clears_a_stale_export_flag(self):
        p = self._p()
        p.store["export_active"] = True
        with _LogCapture():
            p._check_scheduled_import_impl()
        self.assertTrue(p.store["import_active"])
        self.assertFalse(p.store["export_active"])

    def test_a_schedule_whose_window_closed_while_offline_is_still_dropped(self):
        p = self._p(connected=False)
        p._scheduled_import_missed_its_window.return_value = True
        with _LogCapture():
            p._check_scheduled_import_impl()
        self.assertIsNone(p.store["import_scheduled_time"])


# ================================================================
# Batch A, point c - a pause that could not reach the inverter owes the floors too
# ================================================================

class TestAPauseOfflineOwesTheFloorsToo(unittest.TestCase):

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
                        "import_active": True, "export_active": False,
                        "import_charge_cutoff_pct": 60.0, "vpp_cutoff_raised": True})
        return p

    def _pause(self, p):
        with _LogCapture() as cap:
            p._disengage_to_safe_baseline("Pause")
        return cap

    def _retry(self, p):
        with _LogCapture() as cap:
            p._retry_vpp_handback()
        return cap

    def test_the_floors_and_the_ceiling_follow_the_confirmed_hand_back_once(self):
        m = RA._modbus(connected=False)
        p = self._plugin(m)
        self._pause(p)
        m.set_charge_cutoff.assert_not_called()
        p._write_policy_floors.assert_not_called()
        self.assertTrue(p.store["handback_floors_owed"])
        self._retry(p)                                  # still offline: nothing
        m.set_charge_cutoff.assert_not_called()
        m.connected = True
        cap = self._retry(p)
        m.set_self_consumption.assert_called_once_with()
        m.set_charge_cutoff.assert_called_once_with(100.0)
        p._write_policy_floors.assert_called_once_with()
        self.assertFalse(p.store["handback_floors_owed"])
        self.assertFalse(p.store["vpp_handback_pending"])
        self.assertTrue(any("discharge floor is reset to 5%" in m_ for m_ in cap.text()),
                        cap.text())
        self._retry(p)                                  # and not again
        m.set_charge_cutoff.assert_called_once_with(100.0)
        p._write_policy_floors.assert_called_once_with()

    def test_a_refused_hand_back_owes_them_too(self):
        m = RA._modbus(sc_ok=False)
        p = self._plugin(m)
        self._pause(p)
        self.assertTrue(p.store["handback_floors_owed"])
        m.set_charge_cutoff.reset_mock()
        p._write_policy_floors.reset_mock()
        m.set_self_consumption.return_value = True
        self._retry(p)
        m.set_charge_cutoff.assert_called_once_with(100.0)
        p._write_policy_floors.assert_called_once_with()

    def test_nothing_is_written_until_self_consumption_is_confirmed(self):
        m = RA._modbus(connected=False)
        p = self._plugin(m)
        self._pause(p)
        m.connected = True
        m.set_self_consumption.return_value = False
        self._retry(p)
        m.set_charge_cutoff.assert_not_called()
        p._write_policy_floors.assert_not_called()
        self.assertTrue(p.store["handback_floors_owed"])

    def test_a_refused_floor_write_is_said_once_and_not_sent_every_tick(self):
        m = RA._modbus(connected=False)
        p = self._plugin(m)
        self._pause(p)
        m.connected = True
        m.set_charge_cutoff.return_value = False
        cap = self._retry(p)
        self.assertFalse(p.store["handback_floors_owed"])
        self.assertEqual(len(cap.text("WARNING")), 1, cap.text())
        self._retry(p)
        self.assertEqual(m.set_charge_cutoff.call_count, 1)

    def test_the_debt_is_kept_if_the_link_drops_during_the_writes(self):
        m = RA._modbus(connected=False)
        p = self._plugin(m)
        self._pause(p)
        m.connected = True

        def _drop(*a, **k):
            m.connected = False
            return False
        m.set_charge_cutoff.side_effect = _drop
        self._retry(p)
        self.assertTrue(p.store["handback_floors_owed"])

    def test_a_debt_kept_through_a_dropped_link_is_paid_when_the_link_returns(self):
        """Audit of batch C, point C1. Self Consumption is confirmed, so
        vpp_handback_pending is cleared, and then the link drops during the
        ceiling write. The floors are still owed, and the retry used to return
        at once because nothing was "pending": the debt waited for some later,
        unrelated hand-back. The owed flag alone now carries the retry."""
        m = RA._modbus(connected=False)
        p = self._plugin(m)
        self._pause(p)
        m.connected = True

        def _drop(*a, **k):
            m.connected = False
            return False
        m.set_charge_cutoff.side_effect = _drop
        self._retry(p)
        self.assertFalse(p.store["vpp_handback_pending"])
        self.assertTrue(p.store["handback_floors_owed"])
        self.assertEqual(m.set_charge_cutoff.call_count, 1)

        self._retry(p)                                  # link still down: nothing
        self.assertEqual(m.set_charge_cutoff.call_count, 1)

        m.connected = True
        m.set_charge_cutoff.side_effect = None
        m.set_charge_cutoff.return_value = True
        cap = self._retry(p)
        self.assertEqual(m.set_charge_cutoff.call_count, 2)
        m.set_charge_cutoff.assert_called_with(100.0)
        self.assertEqual(p._write_policy_floors.call_count, 2)
        self.assertFalse(p.store["handback_floors_owed"])
        self.assertTrue(any("discharge floor is reset to 5%" in m_ for m_ in cap.text()),
                        cap.text())
        # Self Consumption was confirmed the first time and is not written again.
        m.set_self_consumption.assert_called_once_with()

        self._retry(p)                                  # paid: and not again
        self.assertEqual(m.set_charge_cutoff.call_count, 2)

    def test_a_floors_debt_alone_stands_down_for_whoever_has_the_inverter(self):
        """The owed-only retry keeps every gate the pending one has: an import, an
        export, a Flux claim or a VPP window writes its own floors."""
        for label, setup in (
                ("import running", lambda p: p.store.update({"import_active": True})),
                ("export running", lambda p: p.store.update({"export_active": True})),
                ("VPP window",     lambda p: p.store.update({"vpp_state": plugin.VPP_ACTIVE})),
                ("Flux claim",     lambda p: setattr(p, "flux_executor",
                                                     MagicMock(owns_control=True)))):
            with self.subTest(case=label):
                m = RA._modbus()
                p = self._plugin(m)
                p.store.update({"import_active": False, "vpp_handback_pending": False,
                                "handback_floors_owed": True})
                setup(p)
                self._retry(p)
                m.set_charge_cutoff.assert_not_called()
                p._write_policy_floors.assert_not_called()
                m.set_self_consumption.assert_not_called()
                self.assertFalse(p.store["handback_floors_owed"])

    def test_a_confirmed_pause_owes_nothing(self):
        m = RA._modbus()
        p = self._plugin(m)
        self._pause(p)
        self.assertFalse(p.store["handback_floors_owed"])

    def test_a_flux_claim_takes_both_debts_and_nothing_is_written(self):
        m = RA._modbus(connected=False)
        p = self._plugin(m)
        self._pause(p)
        m.connected = True
        p.flux_executor = MagicMock()
        p.flux_executor.owns_control = True
        self._retry(p)
        m.set_self_consumption.assert_not_called()
        m.set_charge_cutoff.assert_not_called()
        p._write_policy_floors.assert_not_called()
        self.assertFalse(p.store["handback_floors_owed"])
        self.assertFalse(p.store["vpp_handback_pending"])

    def test_an_ordinary_failed_hand_back_does_not_touch_the_floors(self):
        """An Axle window or an import that ended on its own resets its own floors;
        only its Self Consumption write is retried."""
        m = RA._modbus()
        p = self._plugin(m)
        p.store.update({"import_active": False, "vpp_handback_pending": True,
                        "handback_floors_owed": False})
        self._retry(p)
        m.set_self_consumption.assert_called_once_with()
        m.set_charge_cutoff.assert_not_called()
        p._write_policy_floors.assert_not_called()


# ================================================================
# Finding 43 - a battery level that is not known yet is not an empty battery
# ================================================================

class TestThePreChargeCheckDoesNotReadUnknownAsEmpty(unittest.TestCase):

    def _p(self, inverter_data):
        p = TP.TestVppShortfallAlert()._p(soc_pct=50.0)
        p.latest_inverter_data = inverter_data
        return p

    def _event(self):
        return TP.TestVppShortfallAlert._event()

    def test_no_reading_since_the_start_sends_no_battery_low_alert(self):
        for unknown in ({}, {"batterySoc": None}, {"batterySoc": "n/a"}):
            with self.subTest(data=unknown):
                p = self._p(unknown)
                with _LogCapture() as cap:
                    p._start_vpp_precharge(self._event())
                p._send_pushover.assert_not_called()            # it said "5% short"
                self.assertEqual(cap.text("WARNING"), [])
                said = [m for m in cap.text() if "not known yet" in m]
                self.assertEqual(len(said), 1, cap.text())
                # ... and the window is still taken forward exactly as before.
                p._vpp_transition.assert_called_once_with(plugin.VPP_PRE_CHARGING,
                                                          preempted=True)
                self.assertTrue(p.store["vpp_floor_deferred"])
                self.assertGreater(p.store["vpp_pre_charge_soc"], 0.0)

    def test_a_real_low_reading_still_alerts(self):
        p = self._p({"batterySoc": 5.0})
        with _LogCapture():
            p._start_vpp_precharge(self._event())
        p._send_pushover.assert_called_once()

    def test_a_real_zero_is_a_reading(self):
        p = self._p({"batterySoc": 0.0})
        with _LogCapture():
            p._start_vpp_precharge(self._event())
        p._send_pushover.assert_called_once()


# ================================================================
# Findings 44 and 54 - what was exported inside the paid hour
# ================================================================

class TestTheWindowIntegralNeedsTheWholeWindow(unittest.TestCase):

    @staticmethod
    def _flat(start_s, end_s, watts=-4000, step=60):
        return [(float(t), watts) for t in range(start_s, end_s + 1, step)]

    def test_a_whole_hour_at_the_cap_is_four_kwh(self):
        self.assertAlmostEqual(
            vpp_ledger.integrate_window_kwh(self._flat(-120, 3720), 1.0), 4.0, places=2)

    def test_snapshots_that_stop_at_half_time_are_not_a_measurement(self):
        # It returned 2.0 kWh "measured" for an hour that exported 4.
        self.assertIsNone(vpp_ledger.integrate_window_kwh(self._flat(-120, 1800), 1.0))

    def test_snapshots_that_start_late_are_not_a_measurement(self):
        self.assertIsNone(vpp_ledger.integrate_window_kwh(self._flat(900, 3720), 1.0))

    def test_a_hole_in_the_middle_is_not_a_measurement(self):
        # A restart: nothing from minute 20 to minute 40.
        samples = self._flat(-120, 1200) + self._flat(2400, 3720)
        self.assertIsNone(vpp_ledger.integrate_window_kwh(samples, 1.0))

    def test_a_few_minutes_short_at_each_end_still_counts(self):
        # A late first snapshot and an early last one, each inside the limits.
        kwh = vpp_ledger.integrate_window_kwh(self._flat(120, 3480), 1.0)
        self.assertAlmostEqual(kwh, 4.0 * (3360 / 3600), places=2)

    def test_a_gap_just_inside_the_limit_is_bridged(self):
        samples = self._flat(-120, 1200) + self._flat(1200 + 300, 3720)
        self.assertAlmostEqual(vpp_ledger.integrate_window_kwh(samples, 1.0), 4.0, places=2)

    def test_a_reading_that_is_missing_is_left_out_not_counted_as_no_export(self):
        samples = self._flat(-120, 3720)
        holed = [(t, None if t in (600.0, 660.0) else w) for t, w in samples]
        zeroed = [(t, 0.0 if t in (600.0, 660.0) else w) for t, w in samples]
        self.assertAlmostEqual(vpp_ledger.integrate_window_kwh(holed, 1.0), 4.0, places=2)
        self.assertLess(vpp_ledger.integrate_window_kwh(zeroed, 1.0), 3.9)   # what 0 W costs

    def test_a_reading_that_is_not_a_number_cannot_poison_the_sum(self):
        samples = self._flat(-120, 3720)
        samples[10] = (samples[10][0], float("nan"))
        samples[20] = (float("inf"), -4000)
        samples[30] = (samples[30][0], True)
        self.assertAlmostEqual(vpp_ledger.integrate_window_kwh(samples, 1.0), 4.0, places=2)


class TestTheWindowSummaryLeavesOutMissingReadings(unittest.TestCase):
    """_summarise_vpp_event itself, over a real file. A snapshot taken after a
    restart and before the first good inverter read has None for every reading."""

    START = datetime(2026, 9, 5, 18, 30, tzinfo=timezone.utc)
    END   = datetime(2026, 9, 5, 19, 30, tzinfo=timezone.utc)

    def _run(self, blanks=(), pv_w=1500):
        verdict = {}

        class _Dev:
            id = 1
            states = {}

            def updateStatesOnServer(_self, states):
                for st in states:
                    verdict[st["key"]] = st["value"]

        tmp = _tmpdirs.mkdtemp()
        path = os.path.join(tmp, "ev.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for i in range(-2, 63):
                rec = {"type": "snapshot", "event_elapsed_secs": 60.0 * i,
                       "pv_w": pv_w, "battery_w": -3000, "grid_w": -4000,
                       "ems_work_mode": "Remote EMS", "driver": "self"}
                if i in blanks:
                    rec.update(pv_w=None, battery_w=None, grid_w=None)
                fh.write(json.dumps(rec) + "\n")
            fh.write(json.dumps({"type": "event_ended", "export_kwh": 4.24}) + "\n")
        p = _mk()
        p.store["vpp_is_daytime"] = True
        p._vpp_event_log_path = lambda ev: path
        p._find_device = lambda type_id: _Dev()
        p._send_pushover = MagicMock()
        p._record_vpp_ledger_event = MagicMock()
        with _LogCapture():
            p._summarise_vpp_event({"start_time": self.START, "end_time": self.END,
                                    "duration_hrs": 1.0})
        return verdict, p._record_vpp_ledger_event.call_args.kwargs["window_kwh"]

    def test_two_blank_snapshots_do_not_lower_the_paid_hour(self):
        verdict, window_kwh = self._run(blanks=(10, 11))
        self.assertAlmostEqual(window_kwh, 4.0, places=2)        # it read 3.87
        self.assertEqual(verdict["lastVppMinPvW"], 1500)         # it read 0
        self.assertEqual(verdict["lastVppMaxPvW"], 1500)
        self.assertEqual(verdict["lastVppPeakGridExportW"], 4000)
        self.assertEqual(verdict["lastVppPvStatus"], "ran")

    def test_a_long_run_of_blank_snapshots_is_not_measured(self):
        _verdict, window_kwh = self._run(blanks=range(20, 40))
        self.assertIsNone(window_kwh)                            # it read 2.6 "measured"

    def test_a_complete_file_is_unchanged(self):
        verdict, window_kwh = self._run()
        self.assertAlmostEqual(window_kwh, 4.0, places=2)
        self.assertEqual(verdict["lastVppMinPvW"], 1500)


# ================================================================
# Finding 45 - a forecast that does not describe today is not "dark"
# ================================================================

class TestAForecastThatDoesNotCoverTodayIsNotDark(unittest.TestCase):

    NOON = datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)      # 13:00 BST

    def _p(self, forecast, pv_w="absent"):
        p = _mk()
        p.latest_forecast_data = forecast
        p.latest_inverter_data = {} if pv_w == "absent" else {"pvPowerWatts": pv_w}
        return p

    def test_a_forecast_two_days_old_is_unknown_so_daylight(self):
        stale = {"_dawn_times": {"2026-09-05": plugin._london_localise(datetime(2026, 9, 5, 8))},
                 "_hourly_p50_today": {"2026-09-05 08:00:00": 500, "2026-09-05 13:00:00": 5000},
                 "_hourly_p50_tomorrow": {"2026-09-06 08:00:00": 500}}
        self.assertTrue(self._p(stale)._export_is_daylight(self.NOON))
        # ... whatever the panels read: 0 W under battery-first is the curtailment.
        self.assertTrue(self._p(stale, pv_w=0)._export_is_daylight(self.NOON))

    def test_a_dawn_with_no_dusk_is_half_a_forecast_so_daylight(self):
        half = {"_dawn_times": {"2026-09-07": plugin._london_localise(datetime(2026, 9, 7, 8))},
                "_hourly_p50_today": {"2026-09-06 13:00:00": 5000}}
        self.assertTrue(self._p(half)._export_is_daylight(self.NOON))

    def test_a_dull_day_the_forecast_does_cover_is_dark(self):
        dull = {"_dawn_times": {"2026-09-06": plugin._london_localise(datetime(2026, 9, 6, 8))},
                "_hourly_p50_today": {"2026-09-07 12:00:00": 120, "2026-09-07 13:00:00": 300}}
        self.assertFalse(self._p(dull)._export_is_daylight(self.NOON))
        self.assertFalse(self._p(dull, pv_w=40)._export_is_daylight(self.NOON))
        self.assertFalse(self._p(dull, pv_w=None)._export_is_daylight(self.NOON))

    def test_on_that_dull_day_real_sun_on_the_panels_overrules_the_forecast(self):
        dull = {"_dawn_times": {"2026-09-06": plugin._london_localise(datetime(2026, 9, 6, 8))},
                "_hourly_p50_today": {"2026-09-07 12:00:00": 120, "2026-09-07 13:00:00": 300}}
        self.assertTrue(self._p(dull, pv_w=650)._export_is_daylight(self.NOON))

    def test_a_whole_forecast_for_today_is_read_as_before(self):
        whole = TP.TestDriveVppExport.solar_day_forecast()
        self.assertTrue(self._p(whole)._export_is_daylight(self.NOON))
        self.assertFalse(self._p(whole)._export_is_daylight(TP.TestDriveVppExport.MIDNIGHT))
        # Live sun does not overrule a whole forecast that says it is past dusk.
        self.assertFalse(self._p(whole, pv_w=650)
                         ._export_is_daylight(TP.TestDriveVppExport.MIDNIGHT))


# ================================================================
# Finding 46 - dawn in the middle of a driven export
# ================================================================

class TestDawnMidWindowChangesToPanelsFirst(unittest.TestCase):

    def _p(self, mode, daytime):
        p = TP.TestDriveVppExport()._mk(pv_w=300, home_w=800, daytime=daytime,
                                        prev_sub="discharge")
        p.flux_executor = None
        p.store["vpp_export_mode"] = mode
        p.modbus.connected = True
        p.modbus.daytime_export.return_value = True
        return p

    def test_a_window_that_began_in_the_dark_goes_panels_first_once_the_sun_is_up(self):
        p = self._p(0x06, daytime=True)
        with _LogCapture() as cap:
            p._drive_vpp_export(p._now)
        p.modbus.daytime_export.assert_called_once_with(10000)
        p.modbus.night_export.assert_not_called()
        self.assertEqual(p.store["vpp_export_mode"], 0x05)
        self.assertEqual(p.store["vpp_export_submode"], "discharge")
        self.assertTrue(any("sun is up" in m for m in cap.text()), cap.text())
        # ... once: the next tick has nothing to write.
        with _LogCapture() as cap:
            p._drive_vpp_export(p._now)
        p.modbus.daytime_export.assert_called_once_with(10000)
        self.assertEqual(cap.text(), [])

    def test_a_refused_change_is_tried_again_from_scratch(self):
        p = self._p(0x06, daytime=True)
        p.modbus.daytime_export.return_value = False
        with _LogCapture() as cap:
            p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_mode"], 0x06)
        self.assertIsNone(p.store["vpp_export_submode"])
        self.assertEqual(len(cap.text("WARNING")), 1)
        p.modbus.daytime_export.return_value = True
        with _LogCapture():
            p._drive_vpp_export(p._now)
        self.assertEqual(p.store["vpp_export_mode"], 0x05)

    def test_dusk_writes_nothing(self):
        """Panels-first with no sun behaves as battery-first: nothing to change."""
        p = self._p(0x05, daytime=False)
        with _LogCapture():
            p._drive_vpp_export(p._now)
        p.modbus.night_export.assert_not_called()
        p.modbus.daytime_export.assert_not_called()
        self.assertEqual(p.store["vpp_export_mode"], 0x05)

    def test_a_dark_window_that_stays_dark_writes_nothing(self):
        p = self._p(0x06, daytime=False)
        with _LogCapture():
            p._drive_vpp_export(p._now)
        p.modbus.night_export.assert_not_called()
        p.modbus.daytime_export.assert_not_called()


# ================================================================
# Batch C audit, lesser (b) - an old forecast at night: assumed, and said as such
# ================================================================

class TestAnOldForecastAtNightIsAssumedNotSeen(unittest.TestCase):
    """A forecast that says nothing about today cannot say it is dark, so the export
    goes panels first: with no sun that does exactly what battery first does, and
    with sun it does not hold the panels at zero. That is the safe answer at 1am
    as much as at 1pm, and it stays. What was wrong is that the plugin then SAID
    the sun was up."""

    NIGHT = datetime(2026, 9, 8, 0, 30, tzinfo=timezone.utc)      # 1:30am BST
    NOON  = datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)      # 1pm BST

    STALE = {"_dawn_times": {"2026-09-05": plugin._london_localise(datetime(2026, 9, 5, 8))},
             "_hourly_p50_today": {"2026-09-05 08:00:00": 500, "2026-09-05 13:00:00": 5000},
             "_hourly_p50_tomorrow": {"2026-09-06 08:00:00": 500}}

    def _p(self, forecast, pv_w=0, mode=None, prev_sub=None):
        p = TP.TestDriveVppExport()._mk(pv_w=pv_w, home_w=800, prev_sub=prev_sub)
        p.flux_executor = None
        p.latest_forecast_data = forecast
        p.store["vpp_export_mode"] = mode
        p.modbus.connected = True
        p.modbus.daytime_export.return_value = True
        return p

    def test_at_night_an_old_forecast_still_answers_panels_first(self):
        self.assertTrue(self._p(self.STALE)._export_is_daylight(self.NIGHT))
        self.assertTrue(self._p({})._export_is_daylight(self.NIGHT))

    def test_the_view_tells_seen_from_assumed(self):
        whole = TP.TestDriveVppExport.solar_day_forecast()
        dull  = {"_dawn_times": {"2026-09-06": plugin._london_localise(datetime(2026, 9, 6, 8))},
                 "_hourly_p50_today": {"2026-09-07 12:00:00": 120, "2026-09-07 13:00:00": 300}}
        half  = {"_dawn_times": {"2026-09-07": plugin._london_localise(datetime(2026, 9, 7, 8))},
                 "_hourly_p50_today": {"2026-09-06 13:00:00": 5000}}
        for forecast, when, pv_w, want in (
                (self.STALE, self.NIGHT, 0,   "assumed"),
                (self.STALE, self.NOON,  0,   "assumed"),
                ({},         self.NIGHT, 0,   "assumed"),
                (half,       self.NOON,  0,   "assumed"),
                (whole,      self.NOON,  0,   "sun"),
                (whole,      TP.TestDriveVppExport.MIDNIGHT, 0, "dark"),
                (dull,       self.NOON,  40,  "dark"),
                (dull,       self.NOON,  650, "sun")):
            p = self._p(forecast, pv_w=pv_w)
            self.assertEqual(p._export_daylight_view(when), want, (forecast, when, pv_w))
            self.assertEqual(p._export_is_daylight(when), want != "dark")

    def test_a_running_export_changes_once_and_does_not_say_the_sun_is_up(self):
        p = self._p(self.STALE, mode=0x06, prev_sub="discharge")
        with _LogCapture() as cap:
            p._drive_vpp_export(self.NIGHT)
        p.modbus.daytime_export.assert_called_once_with(10000)
        self.assertEqual(p.store["vpp_export_mode"], 0x05)
        said = cap.text()
        self.assertEqual(len(said), 1, said)
        self.assertNotIn("sun is up", said[0])
        self.assertIn("forecast does not cover today", said[0])
        self.assertIn("panels first", said[0])
        with _LogCapture() as cap:
            p._drive_vpp_export(self.NIGHT)
        p.modbus.daytime_export.assert_called_once_with(10000)
        self.assertEqual(cap.text(), [])

    def test_an_export_that_starts_then_never_banks_and_says_it_is_an_assumption(self):
        p = self._p(self.STALE)
        with _LogCapture() as cap:
            p._drive_vpp_export(self.NIGHT)
        p.modbus.daytime_export.assert_called_once_with(10000)
        p.modbus.night_export.assert_not_called()
        p.modbus.set_self_consumption.assert_not_called()
        self.assertEqual(p.store["vpp_export_submode"], "discharge")
        said = cap.text()
        self.assertEqual(len(said), 1, said)
        self.assertIn("forecast does not cover today", said[0])

    def test_with_a_forecast_that_does_cover_today_the_words_are_as_before(self):
        p = self._p(TP.TestDriveVppExport.solar_day_forecast(), pv_w=300, mode=0x06,
                    prev_sub="discharge")
        with _LogCapture() as cap:
            p._drive_vpp_export(self.NOON)
        self.assertTrue(any("sun is up" in m for m in cap.text()), cap.text())
        self.assertFalse(any("does not cover today" in m for m in cap.text()), cap.text())
        q = self._p(TP.TestDriveVppExport.solar_day_forecast(), pv_w=300)
        with _LogCapture() as cap:
            q._drive_vpp_export(self.NOON)
        self.assertFalse(any("does not cover today" in m for m in cap.text()), cap.text())


# ================================================================
# Finding 35 - one missed inverter reading does not end a running sale
# ================================================================

class TestOneMissedReadingDoesNotEndARunningSale(FS._FluxCase):

    HHMM = (17, 0)

    def _selling(self):
        p, when = self._at(self.HHMM, soc=80.0)
        with _LogCapture():
            self._run(p, when)
        self.assertEqual(p.store["flux_decision"].mode, plugin._flux_strategy.MODE_EXPORT)
        self.assertTrue(p.flux_executor.owns_control)
        self.assertIsNotNone(p.store["flux_applied_key"])
        return p, when

    def _tick(self, p, when, n, reading=True):
        """One supervisor pass 10 s x n on. reading=False: the direct read fails."""
        at = when + timedelta(seconds=10 * n)
        if reading:
            p.latest_inverter_data["_read_at"] = at.timestamp() - 1
            p.modbus.read_power_flows = lambda: {
                "batterySoc": 80.0, "pvPowerWatts": 0.0, "homePowerWatts": 500.0,
                "gridPowerWatts": -4000.0, "batteryPowerWatts": -4500.0}
        else:
            p.latest_inverter_data["_read_at"] = at.timestamp() - 60   # the cache is old
            p.modbus.read_power_flows = lambda: None
        with _LogCapture() as cap:
            self._run(p, when, at=at)
        return cap

    def test_one_miss_is_ridden_out_with_nothing_sent(self):
        p, when = self._selling()
        calls = len(p.flux_executor.calls)
        cap = self._tick(p, when, 1, reading=False)
        self.assertTrue(p.flux_executor.owns_control)            # it handed back
        self.assertEqual(len(p.flux_executor.calls), calls)      # no step at all
        self.assertIsNotNone(p.store["flux_applied_key"])
        self.assertIn("held", p.store["flux_status"])
        said = [m for m in cap.text() if "could not be refreshed" in m]
        self.assertEqual(len(said), 1, cap.text())
        self.assertFalse(any("Control handed back" in m for m in cap.text()))
        # The reading returns: the plan is renewed and the count starts again.
        self._tick(p, when, 2)
        self.assertTrue(p.flux_executor.owns_control)
        self.assertEqual(len(p.flux_executor.calls), calls + 1)
        self.assertIsNotNone(p.flux_executor.calls[-1]["target"])
        self.assertEqual(p.store["flux_observation_misses"], 0)

    def test_the_third_miss_in_a_row_hands_back_and_it_is_said_once(self):
        p, when = self._selling()
        said = []
        for n in (1, 2):
            said += self._tick(p, when, n, reading=False).text()
            self.assertTrue(p.flux_executor.owns_control, f"released on miss {n}")
        self.assertEqual(sum("could not be refreshed. The plan" in m for m in said), 1, said)
        cap = self._tick(p, when, 3, reading=False)
        self.assertFalse(p.flux_executor.owns_control)
        self.assertIsNone(p.flux_executor.calls[-1]["target"])
        self.assertTrue(any("Control handed back" in m for m in cap.text()), cap.text())
        self.assertEqual(p.store["flux_status"], "no usable inverter reading")

    def test_two_misses_a_reading_and_two_more_never_hand_back(self):
        p, when = self._selling()
        for n, reading in ((1, False), (2, False), (3, True), (4, False), (5, False)):
            self._tick(p, when, n, reading=reading)
            self.assertTrue(p.flux_executor.owns_control, f"released at tick {n}")

    def test_a_plan_whose_lease_has_run_out_is_not_held(self):
        """The lease ends at the next band edge or window end. Seven o'clock must
        not wait on a reading."""
        p, when = self._selling()
        until = p.store["flux_decision"].decision_until
        at = until + timedelta(seconds=1)
        p.latest_inverter_data["_read_at"] = at.timestamp() - 60
        p.modbus.read_power_flows = lambda: None
        with _LogCapture():
            self._run(p, when, at=at)
        self.assertFalse(p.flux_executor.owns_control)

    def test_a_plan_the_inverter_never_confirmed_is_not_held(self):
        p, when = self._selling()
        p.store["flux_applied_key"] = None
        self._tick(p, when, 1, reading=False)
        self.assertFalse(p.flux_executor.owns_control)


# ================================================================
# Finding 42 - a refused baseline is said, once
# ================================================================

class TestARefusedBaselineIsSaidOnce(unittest.TestCase):

    def _p(self):
        p = FS._mk_plugin()
        p.flux_executor = FS._FakeExecutor(owns=True)
        return p

    @staticmethod
    def _refuse(ex, text):
        def _raise(**kw):
            raise ValueError(text)
        ex.configure_baseline = _raise

    def test_the_refusal_is_a_warning_once_however_many_ticks_it_lasts(self):
        p = self._p()
        self._refuse(p.flux_executor, "Invalid baseline cutoff")
        with _LogCapture() as cap:
            for _ in range(5):
                self.assertIs(p._flux_ensure_executor(), p.flux_executor)
        warned = cap.text("WARNING")
        self.assertEqual(len(warned), 1, cap.text())
        self.assertIn("Invalid baseline cutoff", warned[0])
        self.assertIn("could not be brought up to date", warned[0])

    def test_a_different_refusal_is_said_again(self):
        p = self._p()
        with _LogCapture() as cap:
            self._refuse(p.flux_executor, "Invalid baseline cutoff")
            p._flux_ensure_executor()
            self._refuse(p.flux_executor, "Invalid baseline power")
            p._flux_ensure_executor()
            p._flux_ensure_executor()
        self.assertEqual(len(cap.text("WARNING")), 2, cap.text())

    def test_it_says_when_it_clears_and_starts_again_after(self):
        p = self._p()
        ex = p.flux_executor
        good = ex.configure_baseline
        with _LogCapture() as cap:
            self._refuse(ex, "Invalid baseline cutoff")
            p._flux_ensure_executor()
            ex.configure_baseline = good
            p._flux_ensure_executor()
            p._flux_ensure_executor()
            self._refuse(ex, "Invalid baseline cutoff")
            p._flux_ensure_executor()
        self.assertEqual(len(cap.text("WARNING")), 2, cap.text())
        self.assertEqual(sum("up to date again" in m for m in cap.text()), 1, cap.text())

    def test_a_baseline_that_is_taken_says_nothing(self):
        p = self._p()
        with _LogCapture() as cap:
            p._flux_ensure_executor()
        self.assertEqual(cap.text(), [])
        self.assertEqual(len(p.flux_executor.baselines), 1)

    def test_the_refusal_before_a_release_is_said_too_and_the_release_goes_on(self):
        p = self._p()
        self._refuse(p.flux_executor, "Invalid baseline power")
        with _LogCapture() as cap:
            result = p._flux_release("a test")
        self.assertEqual(result, "released")
        self.assertEqual(len(cap.text("WARNING")), 1, cap.text())



# ================================================================
# Finding 65 - a day's figure is never the size of the lifetime counter
# ================================================================

def _counters(pv=7600.0, home=4000.0, imp=57.0, exp=3590.0, chg=2470.0, dis=2390.0):
    return {"pv": pv, "home": home, "gridImport": imp, "gridExport": exp,
            "batteryCharge": chg, "batteryDischarge": dis}


class TestADayIsNeverTheSizeOfTheLifetimeCounter(unittest.TestCase):
    """Two wrong reads, one after the other, and one wild read by itself."""

    D1  = DE.D1
    MID = DE.MID_D1

    def _morning(self):
        """Anchored at midnight, 10 kWh of solar by mid-morning."""
        d = de.DailyEnergy()
        d.observe(_counters(), self.MID + 10, self.D1)
        d.observe(_counters(pv=7610.0), self.MID + 3600, self.D1)
        self.assertEqual(d.today()["values"]["pv"], 10.0)
        return d

    def test_a_low_pair_then_the_true_value_does_not_give_a_lifetime_sized_day(self):
        d = self._morning()
        d.observe(_counters(pv=12.0), self.MID + 7200, self.D1)      # low, not zero
        d.observe(_counters(pv=12.0), self.MID + 7215, self.D1)      # and again: re-based
        self.assertEqual(d.last_backwards, ("pv",))
        for step in (7230, 7245, 7260):                              # the true value returns
            d.observe(_counters(pv=7611.0), self.MID + step, self.D1)
            pv = d.today()["values"]["pv"]
            self.assertTrue(pv is None or pv < 50.0,
                            f"today's solar read {pv} kWh {step} s after midnight")
        self.assertEqual(d.today()["implausible"], ())

    def test_the_true_value_returning_is_re_anchored_and_said(self):
        d = self._morning()
        d.observe(_counters(pv=12.0), self.MID + 7200, self.D1)
        d.observe(_counters(pv=12.0), self.MID + 7215, self.D1)
        d.observe(_counters(pv=7611.0), self.MID + 7230, self.D1)
        self.assertEqual(d.last_jumps, ())                           # one read proves nothing
        d.observe(_counters(pv=7611.0), self.MID + 7245, self.D1)
        self.assertEqual(d.last_jumps, ("pv",))
        self.assertEqual(d.today()["sources"]["pv"], "late")
        d.observe(_counters(pv=7613.0), self.MID + 7300, self.D1)
        self.assertEqual(d.last_jumps, ())
        self.assertEqual(d.today()["values"]["pv"], 2.0)

    def test_one_wild_read_is_not_taken_and_the_morning_is_kept(self):
        d = self._morning()
        d.observe(_counters(pv=429500.0), self.MID + 7200, self.D1)  # one spike
        self.assertEqual(d.today()["values"]["pv"], 10.0)
        d.observe(_counters(pv=7611.0), self.MID + 7215, self.D1)    # the true value
        d.observe(_counters(pv=7612.0), self.MID + 7230, self.D1)
        self.assertEqual(d.last_backwards, ())
        self.assertEqual(d.last_jumps, ())
        self.assertEqual(d.today()["values"]["pv"], 12.0)
        self.assertEqual(d.today()["sources"]["pv"], "midnight")

    def test_a_first_reading_after_a_week_off_is_taken_at_once(self):
        d = self._morning()
        later = self.MID + 7 * 86400 + 3600
        day   = "2026-09-11"
        d.observe(_counters(pv=7610.0 + 320.0), later, day)          # 46 kWh a day: honest
        self.assertEqual(d.last_jumps, ())
        self.assertEqual(d.latest["pv"]["kwh"], 7930.0)

    def test_an_honest_step_inside_a_day_is_still_taken(self):
        d = self._morning()
        d.observe(_counters(pv=7700.0), self.MID + 3660, self.D1)    # +90 kWh: odd, but possible
        self.assertEqual(d.today()["values"]["pv"], 100.0)

    def test_a_running_day_over_the_ceiling_reads_unknown_and_is_named(self):
        d = self._morning()
        d.anchors[self.D1]["values"]["pv"] = 12.0                    # a wrong anchor, however made
        t = d.today()
        self.assertIsNone(t["values"]["pv"])
        self.assertEqual(t["implausible"], ("pv",))
        self.assertEqual(t["values"]["home"], 0.0)                   # the rest are untouched

    def test_a_finished_day_over_the_ceiling_reads_unknown_and_is_named(self):
        d = de.DailyEnergy()
        d.observe(_counters(), self.MID + 10, self.D1)
        d.observe(_counters(pv=7640.0), DE.MID_D2 + 10, DE.D2)
        self.assertEqual(d.completed(self.D1)["values"]["pv"], 40.0)
        self.assertEqual(d.completed(self.D1)["implausible"], ())
        d.anchors[self.D1]["values"]["pv"] = 12.0
        done = d.completed(self.D1)
        self.assertIsNone(done["values"]["pv"])
        self.assertEqual(done["implausible"], ("pv",))


class TestThePluginSaysAnImpossibleDayOnce(unittest.TestCase):

    def _observe(self, p, pv, at):
        with patch.object(plugin, "_local_today_str", return_value=DE.D1):
            p._observe_energy_counters(DE._data(pv=pv, read_at=DE.MID_D1 + at))

    def test_the_store_never_carries_the_lifetime_figure(self):
        p = _mk()
        with _LogCapture():
            self._observe(p, 7600.0, 20)
            self._observe(p, 7610.0, 3600)
            self._observe(p, 12.0, 7200)
            self._observe(p, 12.0, 7215)
            for at in (7230, 7245, 7260, 7275):
                self._observe(p, 7611.0, at)
                self.assertLess(p.store["pv_daily_kwh"], 50.0)

    def test_a_counter_that_jumps_and_stays_is_said_once_in_words(self):
        p = _mk()
        with _LogCapture() as cap:
            self._observe(p, 7600.0, 20)
            self._observe(p, 7610.0, 3600)
            self._observe(p, 12.0, 7200)
            self._observe(p, 12.0, 7215)
            for at in (7230, 7245, 7260, 7275):
                self._observe(p, 7611.0, at)
        said = [m for m in cap.text("WARNING") if "more than a day's energy" in m]
        self.assertEqual(len(said), 1, cap.text())
        self.assertIn("solar", said[0])
        self.assertNotIn("pv", said[0])
        self.assertTrue(said[0].isascii())

    def test_an_impossible_running_figure_is_said_once_and_the_last_good_one_kept(self):
        p = _mk()
        with _LogCapture() as cap:
            self._observe(p, 7600.0, 20)
            self._observe(p, 7610.0, 3600)
            self.assertEqual(p.store["pv_daily_kwh"], 10.0)
            p.daily_energy.anchors[DE.D1]["values"]["pv"] = 12.0     # a wrong anchor
            for at in (3660, 3720, 3780):
                self._observe(p, 7610.5, at)
        self.assertEqual(p.store["pv_daily_kwh"], 10.0)
        said = [m for m in cap.text("WARNING") if "a day cannot hold" in m]
        self.assertEqual(len(said), 1, cap.text())
        self.assertIn("solar", said[0])
        self.assertIn("200 kWh", said[0])
        self.assertTrue(said[0].isascii())



# ================================================================
# Batch C audit, lesser (c) - the "said once" record survives a restart
# ================================================================

class TestTheImpossibleDayIsNotSaidAgainAfterARestart(unittest.TestCase):
    """The record of having said it lived only in memory, as (day, (names,)). It was
    not saved, so a restart on the same day said it again; and saved as it stood
    it would come back from JSON as [day, [names]], which never equals the tuple
    the check compares it with, and be said again all the same."""

    def _observe(self, p, pv, at):
        with patch.object(plugin, "_local_today_str", return_value=DE.D1):
            p._observe_energy_counters(DE._data(pv=pv, read_at=DE.MID_D1 + at))

    def _impossible(self):
        """A plugin that has just said, once, that today's solar figure is impossible."""
        p = _mk()
        with _LogCapture() as cap:
            self._observe(p, 7600.0, 20)
            self._observe(p, 7610.0, 3600)
            p.daily_energy.anchors[DE.D1]["values"]["pv"] = 12.0     # a wrong anchor
            for at in (3660, 3720, 3780):
                self._observe(p, 7610.5, at)
        self.assertEqual(len([m for m in cap.text("WARNING") if "a day cannot hold" in m]), 1)
        self.assertEqual(p.store["energy_implausible_logged"], (DE.D1, ("pv",)))
        return p

    def _restart(self, p):
        """Save for real, then load into a new plugin on the same folder."""
        with patch.object(plugin, "_local_today_str", return_value=DE.D1):
            plugin.Plugin._save_accumulators(p)
            q = DE._mk(p.data_dir)
            q.debug = False
            q._load_accumulators()
        return q

    def test_the_record_is_saved_in_a_form_json_can_hold(self):
        p = self._impossible()
        with patch.object(plugin, "_local_today_str", return_value=DE.D1):
            plugin.Plugin._save_accumulators(p)
        with open(os.path.join(p.data_dir, "accumulators.json"), encoding="utf-8") as fh_:
            self.assertEqual(json.load(fh_)["energy_implausible_logged"], [DE.D1, ["pv"]])

    def test_it_comes_back_as_the_tuple_the_check_compares_with(self):
        q = self._restart(self._impossible())
        self.assertEqual(q.store["energy_implausible_logged"], (DE.D1, ("pv",)))
        self.assertIsInstance(q.store["energy_implausible_logged"], tuple)
        self.assertIsInstance(q.store["energy_implausible_logged"][1], tuple)

    def test_the_same_impossible_figure_is_not_said_again(self):
        q = self._restart(self._impossible())
        with _LogCapture() as cap:
            for at in (3840, 3900, 3960):
                self._observe(q, 7610.5, at)
        self.assertEqual([m for m in cap.text("WARNING") if "a day cannot hold" in m], [],
                         cap.text())

    def test_a_different_impossible_figure_is_still_said(self):
        """The record names what was said. Another counter going wrong is news."""
        q = self._restart(self._impossible())
        q.store["energy_implausible_logged"] = plugin.Plugin._implausible_latch(
            [DE.D1, ["grid_import"]])
        with _LogCapture() as cap:
            self._observe(q, 7610.5, 3840)
        self.assertEqual(len([m for m in cap.text("WARNING") if "a day cannot hold" in m]), 1,
                         cap.text())

    def test_a_record_that_is_not_a_day_and_names_is_no_record(self):
        latch = plugin.Plugin._implausible_latch
        for bad in (None, "", "2026-12-06", [], ["2026-12-06"], ["2026-12-06", []],
                    ["2026-12-06", "pv"], [20261206, ["pv"]], ["2026-12-06", [1]],
                    {"day": "2026-12-06"}, ["2026-12-06", ["pv"], "more"]):
            self.assertIsNone(latch(bad), repr(bad))
        self.assertEqual(latch(["2026-12-06", ["pv", "home"]]), ("2026-12-06", ("pv", "home")))
        self.assertEqual(latch(("2026-12-06", ("pv",)), as_json=True), ["2026-12-06", ["pv"]])

    def test_a_day_with_nothing_impossible_saves_no_record(self):
        p = _mk()
        with _LogCapture():
            self._observe(p, 7600.0, 20)
            self._observe(p, 7610.0, 3600)
        q = self._restart(p)
        self.assertIsNone(q.store.get("energy_implausible_logged"))


# ================================================================
# The Modbus driver: findings 72, 73 and 120 to 125
# ================================================================

class _StopThread(Exception):
    """Stands in for Indigo's PluginBase.StopThread, which is matched by name."""


_StopThread.__name__ = "StopThread"


class _Reply:
    """A good holding-register reply."""

    def __init__(self, registers):
        self.registers = list(registers)

    def isError(self):
        return False


class _ExceptionReply:
    """The inverter answering with a Modbus exception code."""

    def __init__(self, code):
        self.exception_code = code

    def isError(self):
        return True


class _Clock:
    """A stand-in for the time module the driver reads."""

    def __init__(self, at=5000.0):
        self.t = at

    def monotonic(self):
        return self.t

    def time(self):
        return 1.8e9 + self.t

    def sleep(self, _seconds):
        pass


class _Inverter:
    """A pymodbus client double: echoes writes, answers reads, records both."""

    def __init__(self, host=None, port=None, timeout=None, retries=None):
        self.built        = (timeout, retries)
        self.comm_params  = type("P", (), {"timeout_connect": timeout})()
        self.retries      = retries
        self.transaction  = type("T", (), {"retries": retries})()
        self.at_tcp       = None      # the timeout in force for the TCP connect
        self.at_read      = []        # (timeout, retries) in force at each read
        self.reads        = []        # every address read
        self.writes       = []        # (address, value) for every write
        self.exceptions   = {}        # address -> exception code to answer with
        self.on_read      = None
        self.regs         = {}

    def connect(self):
        self.at_tcp = self.comm_params.timeout_connect
        return True

    def close(self):
        pass

    def read_holding_registers(self, address=None, count=1, device_id=None):
        self.at_read.append((self.comm_params.timeout_connect, self.transaction.retries))
        self.reads.append(address)
        if self.on_read:
            self.on_read(address)
        if address in self.exceptions:
            return _ExceptionReply(self.exceptions[address])
        if address in self.regs:
            return _Reply([self.regs.get(address + i, 0) for i in range(count)])
        # a lifetime counter of 50.00 kWh in every U64, zero elsewhere
        return _Reply(([0, 0, 0, 5000] * (count // 4) + [0] * (count % 4))[:count])

    def write_register(self, address=None, value=None, device_id=None):
        self.writes.append((address, value))
        self.regs[address] = value
        return _Reply([])

    def write_registers(self, address=None, values=None, device_id=None):
        self.writes.append((address, (values[0] << 16) | values[1]))
        for i, v in enumerate(values):
            self.regs[address + i] = v
        return _Reply([])


def _driver(clock=None, **kw):
    """A connected driver on a documentation address with an _Inverter behind it."""
    m = sm.SigenergyModbus("192.0.2.1", logger=MagicMock(), sleep_func=lambda _s: None, **kw)
    m.client     = _Inverter()
    m._connected = True
    m._last_request_time = 0.0
    return m


class _ModbusCase(unittest.TestCase):

    def setUp(self):
        self.clock = _Clock()
        for target, value in ((("time",), self.clock), (("PYMODBUS_AVAILABLE",), True),
                              (("_ExceptionResponse",), _ExceptionReply)):
            p = patch.object(sm, target[0], value)
            p.start()
            self.addCleanup(p.stop)
        self.built = []

        def _build(**kw):
            self.built.append(_Inverter(**kw))
            return self.built[-1]

        p = patch.object(sm, "ModbusTcpClient", _build, create=True)
        p.start()
        self.addCleanup(p.stop)

    def _info(self, m, needle):
        return [str(c.args[0]) for c in m.logger.info.call_args_list if needle in str(c.args[0])]


class TestASilentInverterCannotHoldTheThreadForFortySeconds(_ModbusCase):
    """Finding 72."""

    def test_the_long_timeout_is_for_the_tcp_connect_only(self):
        m = sm.SigenergyModbus("192.0.2.1", logger=MagicMock(), sleep_func=lambda _s: None)
        self.assertTrue(m.connect())
        client = self.built[0]
        self.assertEqual(client.at_tcp, 10)
        self.assertTrue(client.at_read, "the probe read never ran")
        for timeout, retries in client.at_read:
            self.assertLessEqual(timeout * (retries + 1), 6,
                                 "one unanswered request can still hold the thread too long")

    def test_reads_after_the_connect_keep_the_short_timeout(self):
        m = sm.SigenergyModbus("192.0.2.1", logger=MagicMock(), sleep_func=lambda _s: None)
        m.connect()
        m.read_battery_soc()
        self.assertEqual(self.built[0].at_read[-1], (3, 1))

    def test_the_shutdowns_quicker_settings_are_not_raised(self):
        m = sm.SigenergyModbus("192.0.2.1", logger=MagicMock(), sleep_func=lambda _s: None)
        self.assertTrue(m.connect(timeout=3, retries=0, ignore_backoff=True))
        self.assertEqual(self.built[0].at_read[-1], (3, 0))
        m2 = sm.SigenergyModbus("192.0.2.1", logger=MagicMock(), sleep_func=lambda _s: None)
        self.assertTrue(m2.connect(timeout=1, retries=0))
        self.assertEqual(self.built[1].at_read[-1], (1, 0))


class TestABusyReplyIsNotAnAbsentRegister(_ModbusCase):
    """Finding 73."""

    BLOCKS = {sm.PLANT_LOAD_TOTAL_KWH: "_energyB", sm.PLANT_ESS_CHARGE_TOTAL_KWH: "_energyC"}

    def _sweeps(self, m, n):
        data = {}
        for _ in range(n):
            data = {}
            m._run_slow_reads(data, force_full=True)
        return data

    def _answer(self, m, code):
        for address in list(self.BLOCKS) + [sm.INV_PV_STRING_BLOCK]:
            m.client.exceptions[address] = code

    def test_busy_and_gateway_replies_never_switch_a_block_off(self):
        for code in (5, 6, 10, 11):
            m = _driver()
            self._answer(m, code)
            self._sweeps(m, 6)
            self.assertEqual(m._energy_block_absent, set(), f"exception code {code}")
            self.assertFalse(m._pv_strings_absent, f"exception code {code}")
            m.client.exceptions.clear()
            data = self._sweeps(m, 1)
            self.assertEqual(data.get("homeLifetimeKwh"), 50.0)
            self.assertIn("pvStrings", data)

    def test_a_register_that_is_not_there_still_latches_after_three(self):
        m = _driver()
        self._answer(m, 2)
        self._sweeps(m, 2)
        self.assertEqual(m._energy_block_absent, set())
        self._sweeps(m, 1)
        self.assertEqual(m._energy_block_absent, {"_energyB", "_energyC"})
        self.assertTrue(m._pv_strings_absent)
        before = len(m.client.reads)
        self._sweeps(m, 1)
        after = m.client.reads[before:]
        for address in list(self.BLOCKS) + [sm.INV_PV_STRING_BLOCK]:
            self.assertNotIn(address, after, "a latched block is still being read every cycle")

    def test_a_latched_block_that_answers_three_hours_later_comes_back_and_says_so(self):
        m = _driver()
        self._answer(m, 2)
        self._sweeps(m, 3)
        m.client.exceptions.clear()                      # the inverter is well again
        self.clock.t += 3 * 3600 - 60
        self.assertNotIn("homeLifetimeKwh", self._sweeps(m, 1))      # not yet
        self.clock.t += 120
        data = self._sweeps(m, 1)
        self.assertEqual(data.get("homeLifetimeKwh"), 50.0)
        self.assertEqual(data.get("batteryChargeLifetimeKwh"), 50.0)
        self.assertIn("pvStrings", data)
        self.assertEqual(m._energy_block_absent, set())
        self.assertFalse(m._pv_strings_absent)
        self.assertEqual(len(self._info(m, "answering again")), 3)
        self._sweeps(m, 2)
        self.assertEqual(len(self._info(m, "answering again")), 3, "said once, not every cycle")

    def test_a_block_that_is_really_absent_costs_one_quiet_read_every_three_hours(self):
        m = _driver()
        self._answer(m, 2)
        self._sweeps(m, 3)
        said = len(self._info(m, "not answering"))
        self.assertEqual(said, 3)
        for _ in range(3):
            self.clock.t += 3 * 3600 + 1
            before = len(m.client.reads)
            self._sweeps(m, 4)
            tried = [a for a in m.client.reads[before:] if a == sm.PLANT_LOAD_TOTAL_KWH]
            self.assertEqual(len(tried), 1, "one try, then latched again")
            self.assertIn("_energyB", m._energy_block_absent)
        self.assertEqual(len(self._info(m, "not answering")), said, "the re-latch is not announced")
        for line in self._info(m, "not answering"):
            self.assertNotIn("restart", line)
            self.assertTrue(line.isascii(), line)


class TestAStopRequestIsNotAVerifiedWrite(_ModbusCase):
    """Finding 120."""

    @staticmethod
    def _stop_on_the_throttle(seconds):
        if seconds > 0.5:                 # the 1 s request spacing, not the 0.15 s settle
            raise _StopThread()

    def _real_clock_driver(self):
        m = _driver()
        m._sleep = self._stop_on_the_throttle
        return m

    def test_a_stop_during_the_16_bit_read_back_is_passed_on(self):
        m = self._real_clock_driver()
        with self.assertRaises(_StopThread):
            m._write_single_register(sm.HOLD_ESS_CHARGE_CUTOFF, 1000)
        self.assertEqual(m.client.writes, [(sm.HOLD_ESS_CHARGE_CUTOFF, 1000)])

    def test_a_stop_during_the_32_bit_read_back_is_passed_on(self):
        m = self._real_clock_driver()
        with self.assertRaises(_StopThread):
            m._write_uint32_registers(sm.HOLD_ESS_MAX_CHARGE, 5000)

    def test_any_other_read_back_error_is_still_a_write_that_landed(self):
        m = _driver()

        def _boom(seconds):
            if seconds > 0.5:
                raise RuntimeError("something else")

        m._sleep = _boom
        self.assertTrue(m._write_single_register(sm.HOLD_ESS_CHARGE_CUTOFF, 1000))

    def test_a_stop_during_the_connect_probe_is_not_a_failed_connect(self):
        m = sm.SigenergyModbus("192.0.2.1", logger=MagicMock(),
                               sleep_func=self._stop_on_the_throttle)
        m._last_request_time = self.clock.t           # a request went out this second
        with self.assertRaises(_StopThread):
            m.connect()
        self.assertFalse(m.connected)
        m.logger.error.assert_not_called()
        m._sleep = lambda _s: None
        self.clock.t += 31
        self.assertTrue(m.connect(), "the stop lengthened the reconnect wait")


class TestTheLimitIsWrittenBeforeTheMode(_ModbusCase):
    """Finding 121."""

    def _order(self, m):
        return [address for address, _value in m.client.writes]

    def test_force_charge_sets_the_charge_limit_before_it_commits_the_mode(self):
        for pv_first in (True, False):
            m = _driver()
            self.assertTrue(m.force_charge(5000, cutoff_soc=95.0, pv_first=pv_first))
            order = self._order(m)
            self.assertLess(order.index(sm.HOLD_ESS_MAX_CHARGE), order.index(sm.HOLD_REMOTE_EMS_MODE))
            self.assertLess(order.index(sm.HOLD_REMOTE_EMS_ENABLE), order.index(sm.HOLD_ESS_MAX_CHARGE))
            self.assertIn((sm.HOLD_ESS_MAX_CHARGE, 5000), m.client.writes)
            self.assertIn((sm.HOLD_REMOTE_EMS_MODE, 0x04 if pv_first else 0x03), m.client.writes)
            self.assertIn((sm.HOLD_ESS_CHARGE_CUTOFF, 950), m.client.writes)

    def test_force_discharge_sets_the_discharge_limit_before_it_commits_the_mode(self):
        m = _driver()
        self.assertTrue(m.force_discharge(4000))
        order = self._order(m)
        self.assertLess(order.index(sm.HOLD_ESS_MAX_DISCHARGE), order.index(sm.HOLD_REMOTE_EMS_MODE))

    def test_a_refused_limit_leaves_the_mode_alone(self):
        m = _driver()
        m.client.write_registers = MagicMock(return_value=_ExceptionReply(3))
        self.assertFalse(m.force_charge(5000, pv_first=True))
        self.assertNotIn(sm.HOLD_REMOTE_EMS_MODE, self._order(m))


class TestAnAskedForReadThatFailsIsAskedForAgain(_ModbusCase):
    """Finding 122."""

    def _primed(self):
        m = _driver()
        m._slow_primed = True
        m._slow_cursor = 3            # the rotation is past emsWorkMode (first in the list)
        return m

    def test_a_failed_re_read_after_a_write_is_made_again_next_cycle(self):
        m = self._primed()
        m.mark_slow_read_due("emsWorkMode")
        m.client.exceptions[sm.PLANT_EMS_WORK_MODE] = 6            # busy, this once
        first = {}
        m._run_slow_reads(first)
        self.assertNotIn("emsWorkMode", first)
        m.client.exceptions.clear()
        second = {}
        m._run_slow_reads(second)
        self.assertIn("emsWorkMode", second)
        before = len(m.client.reads)
        m._run_slow_reads({})
        self.assertNotIn(sm.PLANT_EMS_WORK_MODE, m.client.reads[before:], "asked for once it has answered")

    def test_a_register_that_never_answers_goes_back_to_the_rotation(self):
        m = self._primed()
        m.mark_slow_read_due("emsWorkMode")
        m.client.exceptions[sm.PLANT_EMS_WORK_MODE] = 6
        for _ in range(6):
            m._run_slow_reads({})
        self.assertEqual(m.client.reads.count(sm.PLANT_EMS_WORK_MODE), sm.SLOW_DUE_MAX_TRIES)

    def test_marking_a_read_due_waits_for_the_drivers_lock(self):
        m = self._primed()
        m._lock.acquire()
        try:
            t = threading.Thread(target=m.mark_slow_read_due, args=("emsWorkMode",), daemon=True)
            t.start()
            t.join(0.3)
            self.assertTrue(t.is_alive(), "the due set was changed while another thread held the lock")
        finally:
            m._lock.release()
        t.join(5)
        self.assertFalse(t.is_alive())
        data = {}
        m._run_slow_reads(data)
        self.assertIn("emsWorkMode", data)

    def test_a_key_marked_while_the_cycle_is_reading_is_read_next_cycle(self):
        m = self._primed()
        m.mark_slow_read_due("emsWorkMode")
        m.client.on_read = lambda address: (address == sm.PLANT_EMS_WORK_MODE
                                            and m.mark_slow_read_due("dischargeCutoffSoc"))
        m._run_slow_reads({})
        m.client.on_read = None
        data = {}
        m._run_slow_reads(data)
        self.assertIn("dischargeCutoffSoc", data)


class TestLimitsThatNoSiteCouldCarry(_ModbusCase):
    """Finding 123."""

    def test_an_import_cap_of_kilowatts_typed_as_watts_is_refused(self):
        m = _driver()
        self.assertFalse(m.set_grid_import_limit(16_000_000))
        self.assertEqual(m.client.writes, [])
        self.assertTrue(m.connected)
        said = [str(c.args[0]) for c in m.logger.error.call_args_list]
        self.assertEqual(len(said), 1)
        self.assertIn("left as it was", said[0])

    def test_a_real_import_cap_and_the_no_limit_value_are_written(self):
        m = _driver()
        self.assertTrue(m.set_grid_import_limit(16000))
        self.assertTrue(m.set_grid_import_limit(100_000))
        self.assertTrue(m.set_grid_import_limit(4294967295))
        self.assertTrue(m.set_grid_import_limit(0))
        self.assertEqual([v for _a, v in m.client.writes], [16000, 100_000, 4294967295, 0])

    def test_an_export_cap_above_the_inverter_rating_stops_at_the_rating(self):
        m = _driver(inverter_max_w=10000)
        self.assertTrue(m.set_export_limit(40000))
        self.assertEqual(m.client.writes, [(sm.HOLD_GRID_MAX_EXPORT_LIMIT, 10000)])
        self.assertEqual(m.logger.warning.call_count, 1)

    def test_an_export_cap_within_the_rating_is_written_as_given(self):
        m = _driver(inverter_max_w=10000)
        self.assertTrue(m.set_export_limit(4000))
        self.assertTrue(m.set_export_limit(10000))
        self.assertEqual([v for _a, v in m.client.writes], [4000, 10000])
        m.logger.warning.assert_not_called()


class TestA16BitWriteRefusesAValueThatIsNotOne(_ModbusCase):
    """Finding 124."""

    def test_a_bad_value_is_refused_and_the_link_is_left_up(self):
        for bad in (70000, -1, True, 52.0, "520", None):
            m = _driver()
            self.assertFalse(m._write_single_register(sm.HOLD_ESS_CHARGE_CUTOFF, bad), repr(bad))
            self.assertTrue(m.connected, f"{bad!r} was taken for a dead link")
            self.assertEqual(m.client.writes, [], repr(bad))
            self.assertEqual(m.logger.error.call_count, 1)

    def test_the_whole_16_bit_range_is_still_written(self):
        m = _driver()
        for good in (0, 1, 1000, 65535):
            self.assertTrue(m._write_single_register(sm.HOLD_ESS_CHARGE_CUTOFF, good, verify=False))
        self.assertEqual([v for _a, v in m.client.writes], [0, 1, 1000, 65535])


class TestTheReconnectWaitIsThirtySixtyThenTwoMinutes(_ModbusCase):
    """Finding 125."""

    def _try(self, m):
        before = len(self.built)
        with patch.object(_Inverter, "connect", lambda _self: False):   # nothing answers
            m.connect()
        return len(self.built) > before          # was an attempt made at all?

    def test_the_first_retry_comes_after_thirty_seconds(self):
        m = sm.SigenergyModbus("192.0.2.1", logger=MagicMock(), sleep_func=lambda _s: None)
        self.assertTrue(self._try(m))                       # fails: wait 30
        self.assertIn("retry in 30s", str(m.logger.warning.call_args.args[0]))
        self.clock.t += 29
        self.assertFalse(self._try(m))
        self.clock.t += 2
        self.assertTrue(self._try(m), "the first retry was held past 30 s")   # fails: wait 60
        self.clock.t += 59
        self.assertFalse(self._try(m))
        self.clock.t += 2
        self.assertTrue(self._try(m))                       # fails: wait 120
        self.clock.t += 119
        self.assertFalse(self._try(m))
        self.clock.t += 2
        self.assertTrue(self._try(m))                       # fails: still 120
        self.clock.t += 119
        self.assertFalse(self._try(m))
        self.clock.t += 2
        self.assertTrue(self._try(m))

    def test_a_good_connect_puts_the_wait_back_to_thirty(self):
        m = sm.SigenergyModbus("192.0.2.1", logger=MagicMock(), sleep_func=lambda _s: None)
        for _ in range(3):
            self._try(m)
            self.clock.t += 121
        self.assertTrue(m.connect())
        m._connected = False                                # the link drops
        self.clock.t += 121
        self.assertTrue(self._try(m))
        self.assertIn("retry in 30s", str(m.logger.warning.call_args.args[0]))



# ================================================================
# Finding 84 - the status payload does not invent readings
# ================================================================

class TestTheStatusPayloadDoesNotInventReadings(unittest.TestCase):

    def _payload(self, inv):
        p = TC._mk_plugin()
        p.latest_inverter_data = inv
        d = p.get_dashboard_data()
        self.assertNotIn("error", d, d.get("error"))
        return d

    def test_before_the_first_poll_nothing_reads_as_zero_or_on_grid(self):
        d = self._payload({})
        self.assertIsNone(d["battery"]["soc_pct"])
        self.assertIsNone(d["battery"]["power_w"])
        self.assertIsNone(d["solar"]["power_w"])
        self.assertIsNone(d["grid"]["power_w"])
        self.assertIsNone(d["grid"]["status"])
        self.assertIsNone(d["home"]["load_w"])

    def test_real_readings_come_through_and_a_real_zero_stays_zero(self):
        d = self._payload({"batterySoc": 61.04, "pvPowerWatts": 3210, "batteryPowerWatts": -1500,
                           "gridPowerWatts": 0, "homePowerWatts": 4710,
                           "gridStatus": "Off-grid (auto)"})
        self.assertEqual(d["battery"]["soc_pct"], 61.0)
        self.assertEqual(d["battery"]["power_w"], -1500)
        self.assertEqual(d["solar"]["power_w"], 3210)
        self.assertEqual(d["grid"]["power_w"], 0)
        self.assertIsInstance(d["grid"]["power_w"], int)
        self.assertEqual(d["grid"]["status"], "Off-grid (auto)")
        self.assertEqual(d["home"]["load_w"], 4710)

    def test_a_reading_that_is_not_a_number_is_unknown_not_an_error(self):
        d = self._payload({"batterySoc": float("nan"), "pvPowerWatts": None,
                           "batteryPowerWatts": "n/a", "gridPowerWatts": float("inf"),
                           "homePowerWatts": 400, "gridStatus": "On-grid"})
        self.assertIsNone(d["battery"]["soc_pct"])
        self.assertIsNone(d["battery"]["power_w"])
        self.assertIsNone(d["solar"]["power_w"])
        self.assertIsNone(d["grid"]["power_w"])
        self.assertEqual(d["home"]["load_w"], 400)
        self.assertEqual(d["grid"]["status"], "On-grid")



# ================================================================
# Uncertain item 1 - a Saving Session credit is not a part payment of a free hour
# ================================================================

class TestASavingSessionCreditIsNotAPartPayment(unittest.TestCase):
    """The claim is two free hours, 16 kWh and 12 kWh at 24.35p: 390p and 293p."""

    DAY = "2026-09-27"
    H1  = (datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc),
           datetime(2026, 9, 27, 13, 0, tzinfo=timezone.utc))
    H2  = (datetime(2026, 9, 27, 13, 0, tzinfo=timezone.utc),
           datetime(2026, 9, 27, 14, 0, tzinfo=timezone.utc))

    def _ledger(self):
        led = fh.new_ledger()
        fh.record_hours(
            led,
            [{"id": 6540, "start": self.H1[0], "end": self.H1[1], "rate_p": 24.35},
             {"id": 6541, "start": self.H2[0], "end": self.H2[1], "rate_p": 24.35}],
            datetime(2026, 9, 27, 15, 0, tzinfo=timezone.utc),
            lambda dt: (dt + timedelta(hours=1)).strftime("%Y-%m-%d"))
        fh.set_meter_kwh(led, 6540, 17.5)
        fh.set_meter_kwh(led, 6541, 12.0)
        self.assertEqual(fh.expected_pence(led["claims"][self.DAY]), 390 + 293)
        return led

    @staticmethod
    def _credit(cid, amount_p, reason, title):
        return {"id": cid, "posted": "2026-10-05", "amount_p": amount_p, "title": title,
                "reason": reason, "reversed": False}

    def _paid(self, led):
        return sorted(c["amount_p"] for c in led["claims"][self.DAY]["credits"])

    def test_a_saving_session_reward_of_another_size_is_left_alone(self):
        for reason, title in (("SAVING_SESSION_REWARD", "x"), ("", "Saving Session reward"),
                              ("SAVINGSESSION", "")):
            led = self._ledger()
            got = fh.assign_credits(led, [self._credit("s1", 250, reason, title)])
            self.assertEqual(got, [], (reason, title))
            self.assertEqual(self._paid(led), [])
            status = fh.status(led["claims"][self.DAY], datetime(2026, 10, 6, tzinfo=timezone.utc))
            self.assertEqual(status["state"], fh.STATE_AWAITING)

    def test_it_is_offered_again_on_the_next_run(self):
        led = self._ledger()
        c = self._credit("s1", 250, "SAVING_SESSION_REWARD", "x")
        fh.assign_credits(led, [c])
        self.assertEqual(fh.assign_credits(led, [c]), [])
        self.assertEqual(led["assigned_credit_keys"], [])

    def test_under_that_name_a_sum_that_fits_an_hour_or_the_day_still_counts(self):
        led = self._ledger()
        got = fh.assign_credits(led, [self._credit("s1", 390, "SAVING_SESSION_REWARD", "x")])
        self.assertEqual(len(got), 1)
        self.assertEqual(self._paid(led), [390])
        led = self._ledger()
        got = fh.assign_credits(led, [self._credit("s2", 683, "SAVING_SESSION_REWARD", "x")])
        self.assertEqual(len(got), 1)
        self.assertEqual(self._paid(led), [683])

    def test_a_part_payment_under_a_free_electricity_name_counts_as_before(self):
        for reason, title in (("WEEKEND_HAPPY_HOUR", "Weekend Happy Hour"),
                              ("FREE_ELECTRICITY_REWARD", "Free Electricity Reward"),
                              ("SAVING_SESSION_HAPPY_HOUR", "x")):
            led = self._ledger()
            got = fh.assign_credits(led, [self._credit("f1", 250, reason, title)])
            self.assertEqual(len(got), 1, (reason, title))
            self.assertEqual(self._paid(led), [250])


# ================================================================
# Batch C audit, lesser (a) - a Saving Session credit is not offered for ever
# ================================================================

class TestASavingSessionCreditIsNotOfferedForEver(unittest.TestCase):
    """A credit that only a Saving Session name lets in, and whose sum fits no hour
    and no day, was offered to the record again on every run for as long as Octopus
    listed it. After 14 days it is left for good, and that is said once."""

    # The same claim and credits as the class above: two free hours, 390p and 293p.
    DAY     = TestASavingSessionCreditIsNotAPartPayment.DAY
    H1      = TestASavingSessionCreditIsNotAPartPayment.H1
    H2      = TestASavingSessionCreditIsNotAPartPayment.H2
    _ledger = TestASavingSessionCreditIsNotAPartPayment._ledger
    _credit = staticmethod(TestASavingSessionCreditIsNotAPartPayment._credit)
    _paid   = TestASavingSessionCreditIsNotAPartPayment._paid
    POSTED  = datetime(2026, 10, 5, tzinfo=timezone.utc)

    def _session_credit(self, amount_p=250):
        return self._credit("s1", amount_p, "SAVING_SESSION_REWARD", "Saving Session reward")

    def _run(self, led, credits, days_after):
        left = []
        got  = fh.assign_credits(led, credits, now=self.POSTED + timedelta(days=days_after),
                                 left=left)
        return got, left

    def test_inside_fourteen_days_it_is_still_waiting(self):
        led = self._ledger()
        for days in (0, 1, 13, 14):
            got, left = self._run(led, [self._session_credit()], days)
            self.assertEqual((got, left), ([], []), days)
        self.assertEqual(led.get("left_credit_keys") or [], [])

    def test_after_fourteen_days_it_is_left_and_named_once(self):
        led = self._ledger()
        c   = self._session_credit()
        got, left = self._run(led, [c], 15)
        self.assertEqual(got, [])
        self.assertEqual(left, [c])
        for days in (15, 16, 40):
            self.assertEqual(self._run(led, [c], days), ([], []), days)
        self.assertEqual(led["left_credit_keys"], [fh.credit_key(c)])
        self.assertEqual(self._paid(led), [])

    def test_once_left_it_is_not_taken_up_again_when_a_sum_later_fits(self):
        """A part payment under a free-electricity name leaves 250p owed, which is
        the size of the reward left three weeks ago. It is still not for this."""
        led = self._ledger()
        c   = self._session_credit(250)
        self._run(led, [c], 15)
        part = self._credit("f1", 433, "WEEKEND_HAPPY_HOUR", "Weekend Happy Hour")
        got, left = self._run(led, [c, part], 21)
        self.assertEqual(got, [part])
        self.assertEqual(left, [])
        self.assertEqual(self._paid(led), [433])
        self.assertEqual(self._run(led, [c, part], 22), ([], []))
        self.assertEqual(self._paid(led), [433])

    def test_an_old_credit_seen_for_the_first_time_gets_its_one_try(self):
        """The plugin was off for three weeks. A sum that fits is still taken."""
        led = self._ledger()
        got, left = self._run(led, [self._session_credit(390)], 21)
        self.assertEqual(len(got), 1)
        self.assertEqual(left, [])
        self.assertEqual(self._paid(led), [390])
        self.assertEqual(led.get("left_credit_keys") or [], [])

    def test_with_no_claim_it_could_pay_it_is_left_the_same_way(self):
        led = fh.new_ledger()
        c   = self._session_credit()
        self.assertEqual(self._run(led, [c], 3), ([], []))
        self.assertEqual(self._run(led, [c], 15), ([], [c]))
        self.assertEqual(self._run(led, [c], 16), ([], []))

    def test_a_free_electricity_credit_is_never_left(self):
        """One under a free-electricity name with no claim to pay waits, as it always
        has: the meter reading it is waiting for may be the thing that is late."""
        led  = fh.new_ledger()
        c    = self._credit("f1", 250, "WEEKEND_HAPPY_HOUR", "Weekend Happy Hour")
        self.assertEqual(self._run(led, [c], 60), ([], []))
        self.assertEqual(led.get("left_credit_keys") or [], [])

    def test_a_credit_with_no_date_is_not_called_old(self):
        led = self._ledger()
        c   = dict(self._session_credit(), posted="")
        self.assertEqual(self._run(led, [c], 400), ([], []))
        self.assertEqual(led.get("left_credit_keys") or [], [])

    def test_a_caller_that_gives_no_date_leaves_nothing(self):
        led = self._ledger()
        self.assertEqual(fh.assign_credits(led, [self._session_credit()]), [])
        self.assertEqual(led.get("left_credit_keys") or [], [])

    def test_the_list_of_left_credits_does_not_grow_for_ever(self):
        led = fh.new_ledger()
        for n in range(fh.LEFT_KEYS_KEPT + 30):
            self._run(led, [self._session_credit(100 + n)], 15)
        self.assertEqual(len(led["left_credit_keys"]), fh.LEFT_KEYS_KEPT)

    def test_while_it_waits_and_after_it_is_listed_where_a_person_can_see_it(self):
        """It is not counted, so it belongs with the other credits since the hour."""
        led = self._ledger()
        c   = self._session_credit()
        for days in (1, 15):
            self._run(led, [c], days)
            rows = fh.for_display(led, self.POSTED + timedelta(days=days), [c])
            self.assertEqual([(o["amount_p"], o["title"]) for o in rows[0]["other_credits"]],
                             [(250, "Saving Session reward")], days)

    def test_one_that_was_counted_is_not_listed_twice(self):
        led = self._ledger()
        c   = self._session_credit(390)
        self._run(led, [c], 1)
        rows = fh.for_display(led, self.POSTED + timedelta(days=1), [c])
        self.assertEqual(rows[0]["other_credits"], [])
        self.assertEqual([x["amount_p"] for x in rows[0]["credits"]], [390])


class TestThePluginSaysALeftCreditOnce(unittest.TestCase):

    def _ready(self):
        p = FHP._plugin()
        p._record_free_hour_claims(FHP._events(ended_hours_ago=24 * 20))
        posted = (datetime.now(timezone.utc) - timedelta(days=16)).strftime("%Y-%m-%d")
        p.octopus = MagicMock()
        p.octopus.get_import_kwh_between.return_value = 16.0
        p.octopus.get_account_credits.return_value = [
            {"id": "s1", "posted": posted, "amount_p": 250, "title": "Saving Session reward",
             "reason": "SAVING_SESSION_REWARD", "reversed": False}]
        return p, posted

    def test_it_is_said_once_in_words_and_survives_a_restart(self):
        p, posted = self._ready()
        with _LogCapture() as cap:
            p._check_free_hour_credits()
            p._check_free_hour_credits()
        said = [m for m in cap.text() if "Saving Session" in m]
        self.assertEqual(len(said), 1, cap.text())
        day = datetime.strptime(posted, "%Y-%m-%d")
        self.assertIn(f"\u00a32.50 on {day.strftime('%A')} {day.day} {day.strftime('%B')}", said[0])
        self.assertIn("14 days", said[0])
        self.assertTrue(said[0].replace("\u00a3", "").isascii())
        for banned in ("|", "="):
            self.assertNotIn(banned, said[0])
        # The record on disk remembers, so a restart does not say it again.
        self.assertEqual(len(FHP._ledger(p)["left_credit_keys"]), 1)
        q = FHP._plugin()
        q.data_dir = p.data_dir
        q.octopus  = p.octopus
        with _LogCapture() as cap:
            q._check_free_hour_credits()
        self.assertEqual([m for m in cap.text() if "Saving Session" in m], [])


# ================================================================
# Item d - the settings dialog: a hidden box, and what 0 means
# ================================================================

class TestTheDialogAndAHiddenExportLimit(unittest.TestCase):

    def _check(self, **values):
        return _mk().validatePrefsConfigUi(dict(values))

    def test_a_hidden_export_limit_cannot_stop_the_save(self):
        for off in (False, "false", "False", 0, ""):
            with self.subTest(export_enabled=off):
                result = self._check(exportEnabled=off, maxExportKw="40", inverterMaxKw="10.0")
                self.assertTrue(result[0], dict(result[2]) if len(result) > 2 else "")

    def test_a_shown_export_limit_is_checked(self):
        for on in (True, "true", "True"):
            with self.subTest(export_enabled=on):
                result = self._check(exportEnabled=on, maxExportKw="40", inverterMaxKw="10.0")
                self.assertFalse(result[0])
                self.assertEqual(list(result[2].keys()), ["maxExportKw"])
                self.assertTrue(self._check(exportEnabled=on, maxExportKw="4.0",
                                            inverterMaxKw="10.0")[0])

    def test_with_no_export_tick_sent_it_is_checked_as_before(self):
        result = self._check(maxExportKw="40", inverterMaxKw="10.0")
        self.assertFalse(result[0])
        self.assertEqual(list(result[2].keys()), ["maxExportKw"])

    def test_the_shipped_defaults_still_save(self):
        self.assertTrue(self._check(**RA._config_defaults())[0])

    def test_a_site_import_limit_of_0_is_refused_and_told_to_leave_it_blank(self):
        result = self._check(fluxSiteImportLimitKw="0")
        self.assertFalse(result[0])
        text = result[2]["fluxSiteImportLimitKw"]
        self.assertIn("blank", text)
        self.assertIn("0 does not mean no limit", text)
        self.assertTrue(text[0].isupper() and text.endswith("."), text)
        self.assertTrue(text.isascii(), text)
        self.assertTrue(self._check(fluxSiteImportLimitKw="")[0])

    def test_blank_plans_on_the_inverter_rating_and_0_would_stop_every_plan(self):
        """Why 0 is refused and not read as 'no limit'."""
        p = _mk()
        p.pluginPrefs = {"inverterMaxKw": "10.0", "fluxSiteImportLimitKw": ""}
        p._wear_p_per_kwh = lambda: 5.0
        p._flux_planner_floor_pct = lambda: 15.0
        self.assertEqual(p._flux_site().import_limit_w, 10000)
        p.pluginPrefs["fluxSiteImportLimitKw"] = "0"
        self.assertEqual(p._flux_site().import_limit_w, 0)


if __name__ == "__main__":
    unittest.main()
