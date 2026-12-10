#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_solar_shape.py
# Description: The solar forecast's time of day (5.152.0): which clock hour an
#              Open-Meteo figure belongs to, the factors learnt per hour, and how
#              the forecast module and the hourly record use them.
# Author:      CliveS & Claude Fable 5.2
# Date:        10-12-2026 16:00
# Version:     1.0
#
# The label fixtures follow Open-Meteo's documented convention (hourly radiation
# is the mean of the hour BEFORE the timestamp) and the behaviour measured on
# 10-Dec-2026: one UTC offset, the one in force at the request, for a whole reply.
# No real location, address or reading is in this file.

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import test_halfhourly_api  # noqa: F401  (installs the indigo stub and imports plugin)
import _tmpdirs
import openmeteo_forecast as omf
import plugin
import solar_shape as ss


def _epoch(*parts):
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


WINTER_FETCH = _epoch(2026, 12, 10, 9, 0)     # GMT, offset 0
SUMMER_FETCH = _epoch(2026, 7, 1, 9, 0)       # BST, offset +1
BEFORE_AUTUMN_CHANGE = _epoch(2026, 10, 24, 9, 0)   # BST; clocks go back on the 25th
BEFORE_SPRING_CHANGE = _epoch(2027, 3, 27, 9, 0)    # GMT; clocks go forward on the 28th
LONDON = ZoneInfo("Europe/London")


class TestWhichHourAFigureBelongsTo(unittest.TestCase):

    def test_a_figure_is_for_the_hour_that_ends_at_its_label(self):
        self.assertEqual(ss.hour_start_key("2026-12-10T13:00", WINTER_FETCH),
                         "2026-12-10 12:00:00")
        self.assertEqual(ss.hour_start_key("2026-07-01T13:00", SUMMER_FETCH),
                         "2026-07-01 12:00:00")

    def test_the_midnight_label_is_the_last_hour_of_the_day_before(self):
        self.assertEqual(ss.hour_start_key("2026-12-11T00:00", WINTER_FETCH),
                         "2026-12-10 23:00:00")

    def test_labels_carry_the_offset_of_the_day_they_were_fetched(self):
        """A summer day fetched in winter is labelled in GMT: its 12:00 label is
        the hour ending 13:00 on the summer clock."""
        self.assertEqual(ss.hour_start_key("2026-07-01T12:00", WINTER_FETCH),
                         "2026-07-01 12:00:00")
        # and a winter day fetched in summer is labelled an hour ahead
        self.assertEqual(ss.hour_start_key("2026-12-10T13:00", SUMMER_FETCH),
                         "2026-12-10 11:00:00")

    def test_the_day_after_the_clocks_go_back(self):
        """Fetched on the Saturday in BST, Sunday's labels are still BST: the
        label 13:00 is 12:00 GMT, so the hour is the one starting 11:00 GMT."""
        self.assertEqual(ss.hour_start_key("2026-10-25T13:00", BEFORE_AUTUMN_CHANGE),
                         "2026-10-25 11:00:00")
        self.assertEqual(ss.hour_start_key("2026-10-24T13:00", BEFORE_AUTUMN_CHANGE),
                         "2026-10-24 12:00:00")

    def test_the_day_after_the_clocks_go_forward(self):
        """Fetched on the Saturday in GMT, Sunday's labels are still GMT: the
        label 12:00 is the hour 11:00 to 12:00 GMT, which is 12:00 to 13:00 BST."""
        self.assertEqual(ss.hour_start_key("2027-03-28T12:00", BEFORE_SPRING_CHANGE),
                         "2027-03-28 12:00:00")

    def test_a_label_that_cannot_be_read_gives_no_key(self):
        for bad in ("", "yesterday", None, "2026-13-40T99:00"):
            self.assertIsNone(ss.hour_start_key(bad, WINTER_FETCH), bad)

    def test_a_fetch_time_that_cannot_be_read_still_moves_the_hour_back(self):
        self.assertIsNone(ss.reply_offset("never"))
        self.assertIsNone(ss.reply_offset(None))
        self.assertEqual(ss.hour_start_key("2026-12-10T13:00", None),
                         "2026-12-10 12:00:00")

    def test_the_utc_hour_of_a_key(self):
        self.assertEqual(ss.utc_hour_of_key("2026-12-10 12:00:00"), 12)
        self.assertEqual(ss.utc_hour_of_key("2026-07-01 12:00:00"), 11)
        self.assertIsNone(ss.utc_hour_of_key("not a key"))


def _new_rows(day, actual_by_hour, forecast_by_hour, clipped_by_hour=None):
    """Rows as 5.152.0 writes them: one at the first tick of each local hour,
    carrying the day's totals so far and the base forecast for the hour just ended."""
    rows, total, clipped, fc = [], 0.0, 0.0, 0.0
    for hour in range(24):
        rows.append({"date": day, "hour": hour, "pv_today_kwh": round(total, 3),
                     "clipped_min": round(clipped, 1), "forecast_kwh": round(fc, 3),
                     "fc_base_kwh": (forecast_by_hour.get(hour - 1, 0.0)
                                     if hour > 0 else None)})
        total   += actual_by_hour.get(hour, 0.0)
        fc      += forecast_by_hour.get(hour, 0.0)       # the plugin's own running sum
        clipped += (clipped_by_hour or {}).get(hour, 0.0)
    return rows


def _old_rows(day, actual_by_hour, old_bucket_by_hour, clipped_by_hour=None):
    """Rows as 5.151.1 wrote them: a running forecast summed on the old keys, where
    the bucket for local hour h held the energy of the hour before it."""
    rows, total, fc, clipped = [], 0.0, 0.0, 0.0
    for hour in range(24):
        rows.append({"date": day, "hour": hour, "pv_today_kwh": round(total, 3),
                     "clipped_min": round(clipped, 1), "forecast_kwh": round(fc, 3)})
        total   += actual_by_hour.get(hour, 0.0)
        fc      += old_bucket_by_hour.get(hour, 0.0)
        clipped += (clipped_by_hour or {}).get(hour, 0.0)
    return rows


DAY = "2026-12-01"                      # GMT: local hour and UTC hour are the same
ACTUAL   = {9: 0.5, 10: 1.0, 11: 1.5, 12: 1.5, 13: 1.0, 14: 0.5}
FORECAST = {9: 1.0, 10: 1.0, 11: 1.0, 12: 1.0, 13: 1.0, 14: 1.0}


class TestTheHourlyRecord(unittest.TestCase):

    def test_new_rows_give_each_hour_its_actual_and_its_base_forecast(self):
        days = ss.tracking_days(_new_rows(DAY, ACTUAL, FORECAST))
        self.assertEqual(days[DAY][9], (0.5, 1.0))
        self.assertEqual(days[DAY][12], (1.5, 1.0))
        self.assertEqual(days[DAY][3], (0.0, 0.0))

    def test_old_rows_take_the_forecast_from_the_hour_after(self):
        """The old keys were an hour late, so what they showed for 10:00 to 11:00
        was the forecast for 9:00 to 10:00."""
        old_buckets = {hour + 1: kwh for hour, kwh in FORECAST.items()}
        days = ss.tracking_days(_old_rows(DAY, ACTUAL, old_buckets))
        for hour in ACTUAL:
            self.assertEqual(days[DAY][hour], (ACTUAL[hour], FORECAST[hour]), hour)

    def test_an_hour_the_inverter_was_limited_in_is_left_out(self):
        days = ss.tracking_days(_new_rows(DAY, ACTUAL, FORECAST, {11: 30.0}))
        self.assertNotIn(11, days[DAY])
        self.assertIn(10, days[DAY])

    def test_an_old_row_needs_the_next_hour_free_as_well(self):
        old_buckets = {hour + 1: kwh for hour, kwh in FORECAST.items()}
        days = ss.tracking_days(_old_rows(DAY, ACTUAL, old_buckets, {12: 30.0}))
        self.assertNotIn(12, days[DAY])
        self.assertNotIn(11, days[DAY])      # its forecast was summed during hour 12
        self.assertIn(10, days[DAY])

    def test_the_hour_of_the_upgrade_is_left_out(self):
        old_buckets = {hour + 1: kwh for hour, kwh in FORECAST.items()}
        rows = _old_rows(DAY, ACTUAL, old_buckets)
        new  = _new_rows(DAY, ACTUAL, FORECAST)
        mixed = rows[:12] + new[12:]         # upgraded during the hour from 11:00
        days = ss.tracking_days(mixed)
        self.assertNotIn(10, days[DAY])      # old row closing it, new row after
        self.assertEqual(days[DAY][11], (1.5, 1.0))
        self.assertEqual(days[DAY][9], (0.5, 1.0))

    def test_an_hour_with_no_base_forecast_is_left_out(self):
        rows = _new_rows(DAY, ACTUAL, FORECAST)
        rows[11]["fc_base_kwh"] = None       # closes the hour from 10:00
        self.assertNotIn(10, ss.tracking_days(rows)[DAY])

    def test_rubbish_rows_are_ignored(self):
        rows = _new_rows(DAY, ACTUAL, FORECAST) + [
            None, "text", {}, {"date": DAY}, {"date": "not a date", "hour": 3},
            {"date": DAY, "hour": "x"}]
        self.assertEqual(ss.tracking_days(rows)[DAY][9], (0.5, 1.0))
        self.assertEqual(ss.tracking_days(None), {})


def _days(count, actual=None, forecast=None, last="2026-12-01"):
    end = datetime.strptime(last, "%Y-%m-%d")
    rows = []
    for back in range(count):
        day = (end - timedelta(days=back)).strftime("%Y-%m-%d")
        rows += _new_rows(day, actual or ACTUAL, forecast or FORECAST)
    return ss.tracking_days(rows)


class TestTheFactors(unittest.TestCase):

    def test_too_few_days_correct_nothing(self):
        factors, used = ss.hour_factors(_days(ss.SHAPE_MIN_DAYS - 1), "2026-12-02")
        self.assertEqual(factors, {})
        self.assertEqual(used, ss.SHAPE_MIN_DAYS - 1)

    def test_an_hour_that_gives_less_than_forecast_gets_a_factor_under_one(self):
        factors, used = ss.hour_factors(_days(14), "2026-12-02")
        self.assertEqual(used, 14)
        self.assertEqual(factors[9], 0.5)
        self.assertEqual(factors[10], 1.0)
        self.assertEqual(factors[11], 1.5)

    def test_a_day_that_is_only_smaller_than_forecast_teaches_nothing(self):
        """Size is the model blend's job. A day at half the forecast in every hour
        has the forecast's shape exactly, so every factor is one."""
        half = {hour: kwh / 2.0 for hour, kwh in FORECAST.items()}
        factors, _ = ss.hour_factors(_days(14, actual=half), "2026-12-02")
        self.assertEqual(set(factors.values()), {1.0})

    def test_factors_are_held_between_a_half_and_one_and_a_half(self):
        wild = {**ACTUAL, 9: 0.05, 12: 4.0}
        factors, _ = ss.hour_factors(_days(14, actual=wild), "2026-12-02")
        self.assertEqual(factors[9], ss.SHAPE_FACTOR_MIN)
        self.assertEqual(factors[12], ss.SHAPE_FACTOR_MAX)

    def test_the_day_itself_and_days_outside_the_window_are_not_evidence(self):
        days = _days(14)
        self.assertEqual(ss.hour_factors(days, "2026-12-01")[1], 13)
        late = (datetime(2026, 12, 2) + timedelta(days=ss.SHAPE_WINDOW_DAYS + 5))
        self.assertEqual(ss.hour_factors(days, late.strftime("%Y-%m-%d")), ({}, 0))

    def test_an_hour_with_little_forecast_behind_it_gets_no_factor(self):
        thin = {**FORECAST, 15: 0.01}
        factors, _ = ss.hour_factors(_days(14, forecast=thin), "2026-12-02")
        self.assertNotIn(15, factors)

    def test_a_dull_day_is_not_evidence(self):
        dull = {hour: 0.1 for hour in ACTUAL}
        self.assertEqual(ss.hour_factors(_days(14, actual=dull), "2026-12-02"), ({}, 0))

    def test_a_bad_date_corrects_nothing(self):
        self.assertEqual(ss.hour_factors(_days(14), "soon"), ({}, 0))


BUCKET = {f"2026-12-10 {hour:02d}:00:00": wh for hour, wh in
          ((8, 200), (9, 1000), (10, 1500), (11, 1700), (12, 1500), (13, 900), (14, 300))}


class TestApplyingTheFactors(unittest.TestCase):

    def test_energy_moves_between_hours_and_the_total_is_exact(self):
        shaped = ss.apply_factors(BUCKET, {9: 0.5, 12: 1.4})
        self.assertEqual(sum(shaped.values()), sum(BUCKET.values()))
        self.assertLess(shaped["2026-12-10 09:00:00"], BUCKET["2026-12-10 09:00:00"])
        self.assertGreater(shaped["2026-12-10 12:00:00"], BUCKET["2026-12-10 12:00:00"])
        self.assertEqual(set(shaped), set(BUCKET))

    def test_totals_stay_exact_for_awkward_factors(self):
        for factors in ({8: 0.5, 9: 0.777, 10: 1.333, 11: 0.5, 12: 1.5, 13: 1.01, 14: 0.5},
                        {11: 1.5}, {14: 0.5}):
            self.assertEqual(sum(ss.apply_factors(BUCKET, factors).values()),
                             sum(BUCKET.values()), factors)

    def test_nothing_to_do_returns_a_copy(self):
        for factors in ({}, None):
            out = ss.apply_factors(BUCKET, factors)
            self.assertEqual(out, BUCKET)
            self.assertIsNot(out, BUCKET)
        self.assertEqual(ss.apply_factors({}, {9: 0.5}), {})
        self.assertEqual(ss.apply_factors(None, {9: 0.5}), {})

    def test_an_unreadable_hour_leaves_the_whole_day_alone(self):
        for bad in (None, "x", -5, float("nan")):
            broken = dict(BUCKET, **{"2026-12-10 10:00:00": bad})
            out = ss.apply_factors(broken, {9: 0.5})
            self.assertEqual(out["2026-12-10 09:00:00"], 1000, bad)

    def test_a_day_of_no_sun_is_left_alone(self):
        dark = {key: 0 for key in BUCKET}
        self.assertEqual(ss.apply_factors(dark, {9: 0.5}), dark)


class TestTheTableInWords(unittest.TestCase):

    def _check(self, lines):
        for line in lines:
            self.assertTrue(line.isascii(), line)
            self.assertNotIn("|", line)
            self.assertNotIn("=", line)

    def test_the_factors_are_not_applied_as_shipped(self):
        """The replay of the 2am charge and the 4pm sale found no gain from the
        learnt factors (solar_shape.py's header). Turning them on is a decision
        that needs a replay showing one."""
        self.assertFalse(ss.APPLY_LEARNT_FACTORS)

    def test_the_table_says_whether_it_is_applied(self):
        factors = {9: 0.5, 10: 1.0, 12: 1.4}
        off = ss.describe(factors, 23, applied=False)
        on  = ss.describe(factors, 23, applied=True)
        self.assertIn("not applied", off[0])
        self.assertIn("in use", on[0])
        self.assertIn("23 days", off[0])
        self.assertIn("50% less than forecast", off[1])
        self.assertIn("about as forecast", off[2])
        self.assertIn("40% more than forecast", off[3])
        self._check(off + on)

    def test_no_table_says_why(self):
        self.assertIn("4 usable days", ss.describe({}, 4)[0])
        self.assertIn("no hourly record", ss.describe({}, 0)[0])
        self._check(ss.describe({}, 4) + ss.describe({}, 0))


# These tests are about hours, so they must not move with the day they are run
# on: on a clock-change night the real clock puts every key an hour out.
FIXED_NOW = _epoch(2026, 12, 10, 12, 0)            # a winter noon, GMT


def _forecaster(case=None):
    """A forecaster whose clock is FIXED_NOW. With a test case, time.time() in the
    forecast module is pinned too, for that test."""
    tmp = _tmpdirs.mkdtemp()
    f = omf.OpenMeteoForecast(data_dir=tmp, latitude=51.5, longitude=-0.12,
                              optimiser_file=os.path.join(tmp, "o.json"))
    f.logger = MagicMock()
    f.blend_models = []                 # no model fetch: the raw buckets stand
    f._now_local = lambda: datetime.fromtimestamp(FIXED_NOW, tz=LONDON)
    if case is not None:
        pin = patch.object(omf.time, "time", lambda: FIXED_NOW)
        pin.start()
        case.addCleanup(pin.stop)
    return f, tmp


def _fake_arrays(f, labels_and_gti):
    f._fetch_array = lambda _cfg: list(labels_and_gti)


class TestTheForecastModule(unittest.TestCase):

    def setUp(self):
        self.f, self.tmp = _forecaster(self)
        self.today = self.f._now_local().strftime("%Y-%m-%d")
        self.assertEqual(self.today, "2026-12-10")
        self.series = [(f"{self.today}T{hour:02d}:00", gti) for hour, gti in
                       ((9, 100.0), (10, 300.0), (11, 500.0), (12, 500.0),
                        (13, 300.0), (14, 100.0))]
        _fake_arrays(self.f, self.series)

    def _learnable_record(self):
        """Fourteen days in which the hour from 09:00 gave half its forecast."""
        rows = []
        for back in range(1, 15):
            day = (datetime.strptime(self.today, "%Y-%m-%d")
                   - timedelta(days=back)).strftime("%Y-%m-%d")
            rows += _new_rows(day, {9: 0.5, 10: 1.25, 11: 1.25}, {9: 1.0, 10: 1.0, 11: 1.0})
        with open(os.path.join(self.tmp, "intraday_pv_tracking.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(rows, fh)

    def test_each_figure_lands_in_the_hour_before_its_label(self):
        out = self.f._fetch_all_arrays()
        today = out["_hourly_p50_today"]
        self.assertEqual(sorted(today), [f"{self.today} {hour:02d}:00:00"
                                         for hour in range(8, 14)])
        self.assertGreater(today[f"{self.today} 10:00:00"], today[f"{self.today} 09:00:00"])
        self.assertEqual(out["hourKeys"], omf.HOUR_KEYS_START)

    def test_the_day_total_is_what_the_labels_added_up_to(self):
        out = self.f._fetch_all_arrays()
        scale = sum(a["kwp"] * omf.PERFORMANCE_RATIO * a["shade"] for a in self.f.arrays)
        want = sum(gti for _label, gti in self.series) / 1000.0 * scale
        self.assertAlmostEqual(sum(out["_hourly_p50_today"].values()) / 1000.0, want, places=2)
        self.assertEqual(out["todayKwh"], round(want, 1))

    def test_learnt_factors_are_reported_and_not_applied(self):
        self._learnable_record()
        out = self.f._fetch_all_arrays()
        self.assertTrue(out["shapeFactors"])
        self.assertEqual(out["shapeDays"], 14)
        self.assertFalse(out["shapeApplied"])
        self.assertEqual(out["_hourly_p50_today"], out["_hourly_base_today"])

    def test_switched_on_they_move_energy_and_keep_the_total(self):
        self._learnable_record()
        with patch.object(ss, "APPLY_LEARNT_FACTORS", True):
            out = self.f._fetch_all_arrays()
        base, shaped = out["_hourly_base_today"], out["_hourly_p50_today"]
        self.assertTrue(out["shapeApplied"])
        self.assertEqual(sum(shaped.values()), sum(base.values()))
        key = f"{self.today} 09:00:00"
        self.assertLess(shaped[key], base[key])
        self.assertEqual(out["todayKwh"], round(sum(base.values()) / 1000.0, 1))

    def test_a_broken_record_means_no_factors_never_a_fault(self):
        with open(os.path.join(self.tmp, "intraday_pv_tracking.json"), "w",
                  encoding="utf-8") as fh:
            fh.write("{ not json")
        out = self.f._fetch_all_arrays()
        self.assertEqual(out["shapeFactors"], {})
        self.assertFalse(out["shapeApplied"])

    def test_the_factors_are_learnt_once_a_day(self):
        self._learnable_record()
        self.f._fetch_all_arrays()
        with patch.object(omf, "tracking_days", side_effect=AssertionError("read again")):
            self.f._fetch_all_arrays()
            self.assertEqual(self.f.get_shape_summary()[1], 14)

    def test_a_cache_on_the_old_hour_keys_is_not_served(self):
        out = self.f._fetch_all_arrays()
        saved = {k: v for k, v in out.items() if not k.startswith("_dawn")}
        saved["_cached_time"] = 1.0
        old = dict(saved)
        old.pop("hourKeys")
        path = self.f._combined_cache_path()
        for payload, served in ((old, False), (saved, True)):
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            self.f._cached_forecast = None
            self.f._load_combined_cache()
            self.assertEqual(bool(self.f._cached_forecast), served)

    def test_model_rows_use_the_time_their_series_was_fetched(self):
        totals = {}
        cfg = self.f.arrays[0]
        self.f._add_model_rows(totals, cfg, ["2026-07-01T12:00"], [500.0],
                               fetched_at=WINTER_FETCH)
        self.assertEqual(list(totals), ["2026-07-01 12:00:00"])
        totals = {}
        self.f._add_model_rows(totals, cfg, ["2026-07-01T12:00"], [500.0],
                               fetched_at=SUMMER_FETCH)
        self.assertEqual(list(totals), ["2026-07-01 11:00:00"])


class TestTheRecordKeepsTheBaseForecast(unittest.TestCase):

    def _plugin(self, forecast):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.latest_forecast_data = forecast
        return p

    def test_the_hour_just_ended_before_the_factors(self):
        fc = {"hourKeys": "start", "forecastDate": "2026-12-10",
              "_hourly_base_today": {"2026-12-10 11:00:00": 1234},
              "_hourly_p50_today":  {"2026-12-10 11:00:00": 999}}
        p = self._plugin(fc)
        self.assertEqual(p._base_forecast_for_hour("2026-12-10", 11), 1.234)

    def test_an_hour_the_forecast_does_not_have_is_unknown_not_dark(self):
        fc = {"hourKeys": "start", "forecastDate": "2026-12-10",
              "_hourly_base_today": {"2026-12-10 03:00:00": 0, "2026-12-10 11:00:00": 1234}}
        p = self._plugin(fc)
        self.assertEqual(p._base_forecast_for_hour("2026-12-10", 3), 0.0)
        self.assertIsNone(p._base_forecast_for_hour("2026-12-10", 4))

    def test_the_row_written_at_noon_carries_the_hour_from_eleven(self):
        tmp = _tmpdirs.mkdtemp()
        fc = {"hourKeys": "start", "forecastDate": "2026-12-10",
              "_hourly_base_today": {"2026-12-10 10:00:00": 1000, "2026-12-10 11:00:00": 2000,
                                     "2026-12-10 12:00:00": 3000}}
        p = self._plugin(fc)
        p.data_dir, p.logger, p.store = tmp, MagicMock(), {}
        p._day_kwh = lambda _key: 5.0
        noon = datetime(2026, 12, 10, 12, 0, 30, tzinfo=LONDON)
        with patch.object(plugin, "_london_now", return_value=noon):
            p._record_pv_tracking_hour("2026-12-10")
        with open(os.path.join(tmp, "intraday_pv_tracking.json"), encoding="utf-8") as fh:
            rows = json.load(fh)
        self.assertEqual((rows[-1]["hour"], rows[-1]["fc_base_kwh"]), (12, 2.0))

    def test_unknown_is_none_never_zero(self):
        good = {"hourKeys": "start", "forecastDate": "2026-12-10",
                "_hourly_base_today": {"2026-12-10 11:00:00": 1234}}
        cases = (None, {}, dict(good, hourKeys=None), dict(good, forecastDate="2026-12-09"),
                 dict(good, _hourly_base_today={}), dict(good, _hourly_base_today=None),
                 dict(good, _hourly_base_today={"2026-12-10 11:00:00": "x"}))
        for fc in cases:
            self.assertIsNone(self._plugin(fc)._base_forecast_for_hour("2026-12-10", 11), fc)
        self.assertIsNone(self._plugin(good)._base_forecast_for_hour("2026-12-10", -1))


def _labels(fetch_epoch, first_day, days, sun):
    """A reply as Open-Meteo stamps it: every label in the one offset London had
    when it was fetched. sun(utc_hour) is the W/m2 for the hour STARTING then."""
    offset = datetime.fromtimestamp(fetch_epoch, tz=LONDON).utcoffset()
    start = datetime.strptime(first_day, "%Y-%m-%d")
    out = []
    for step in range(24 * days):
        label = start + timedelta(hours=step)
        end_utc = (label - offset).replace(tzinfo=timezone.utc)
        out.append([label.strftime("%Y-%m-%dT%H:%M"),
                    sun((end_utc - timedelta(hours=1)).hour)])
    return out


def _marker_sun(utc_hour):
    """Daylight from 08:00 to 16:00 UTC, with one hour that stands out: 12:00 UTC."""
    if utc_hour == 12:
        return 900.0
    return 100.0 if 8 <= utc_hour <= 15 else 0.0


def _true_marker(day):
    """The London clock hour that starts at 12:00 UTC on `day`."""
    return (datetime.strptime(day, "%Y-%m-%d").replace(hour=12, tzinfo=timezone.utc)
            .astimezone(LONDON).strftime("%H:%M"))


class TestACacheReadAcrossAClockChange(unittest.TestCase):
    """A reply fetched before a clock change and read after it still carries the
    old offset on every label. The time it was fetched has to travel with it,
    through the fresh cache, the fallback cache and the model cache. Run through
    the real class with real cache files: nothing below the network is replaced."""

    CASES = (   # name, cache written (UTC), read (UTC), first day in the reply
        ("spring, fresh cache",    (2027, 3, 28, 0, 50), (2027, 3, 28, 1, 10),  "2027-03-28"),
        ("spring, fallback",       (2027, 3, 28, 0, 10), (2027, 3, 28, 4, 0),   "2027-03-28"),
        ("autumn, fresh cache",    (2026, 10, 25, 0, 45), (2026, 10, 25, 1, 5), "2026-10-25"),
        ("autumn, fallback",       (2026, 10, 24, 23, 30), (2026, 10, 25, 1, 20), "2026-10-25"),
        ("winter, no change",      (2026, 12, 10, 10, 0), (2026, 12, 10, 10, 10), "2026-12-10"),
        ("summer, no change",      (2026, 7, 10, 10, 0),  (2026, 7, 10, 10, 10),  "2026-07-10"),
    )

    def _forecaster(self, models):
        tmp = _tmpdirs.mkdtemp()
        f = omf.OpenMeteoForecast(data_dir=tmp, latitude=52.0, longitude=0.0,
                                  optimiser_file=os.path.join(tmp, "o.json"))
        f.logger = MagicMock()
        f.blend_models = models
        f._network_down_this_cycle = False
        return f, tmp

    def _read(self, f, now, call, get):
        now_local = datetime.fromtimestamp(now, tz=LONDON)
        with patch.object(omf.time, "time", lambda: now), \
             patch.object(omf.time, "sleep", lambda _s: None), \
             patch.object(f, "_now_local", lambda: now_local), \
             patch.object(omf.requests, "get", get):
            return call()

    @staticmethod
    def _down(*_args, **_kwargs):
        """The service answers and refuses, so only a cache can be served. (The
        suite's stand-in for requests has no real exception classes to raise.)"""
        reply = MagicMock()
        reply.status_code = 503
        return reply

    def _markers(self, buckets):
        """{day: [clock hours holding the stand-out figure]} from {key: value}."""
        top = max(buckets.values())
        found = {}
        for key, value in buckets.items():
            if value is not None and value > 0.8 * top:
                found.setdefault(key[:10], []).append(key[11:16])
        return found

    def test_the_array_cache_keeps_its_own_fetch_time(self):
        for name, written, read, first_day in self.CASES:
            f, _tmp = self._forecaster([])
            wrote, now = _epoch(*written), _epoch(*read)
            for array in f.arrays:
                with open(f._array_cache_path(array["name"]), "w", encoding="utf-8") as fh:
                    json.dump({"cached_time": wrote,
                               "data": _labels(wrote, first_day, 6, _marker_sun)}, fh)
            out = self._read(f, now, f._fetch_all_arrays, self._down)
            self.assertIsNotNone(out, name)
            buckets = {}
            for part in ("_hourly_p50_today", "_hourly_p50_tomorrow", "_hourly_p50_ahead"):
                buckets.update(out[part])
            found = self._markers(buckets)
            self.assertGreaterEqual(len(found), 3, name)
            self.assertEqual(found, {day: [_true_marker(day)] for day in found}, name)

    def test_the_model_cache_keeps_its_own_fetch_time(self):
        for name, written, read, first_day in self.CASES:
            f, tmp = self._forecaster(["m1", "m2"])
            wrote, now = _epoch(*written), _epoch(*read)
            for array in f.arrays:
                rows = _labels(wrote, first_day, 6, _marker_sun)
                data = {"time": [r[0] for r in rows], "m1": [r[1] for r in rows],
                        "m2": [r[1] for r in rows]}
                with open(os.path.join(tmp, f"openmeteo_models_{array['name']}.json"), "w",
                          encoding="utf-8") as fh:
                    json.dump({"cached_time": wrote, "data": data}, fh)
            hourly = self._read(f, now, f._fetch_model_hourly, self._down)
            self.assertIsNotNone(hourly, name)
            found = self._markers(hourly["m1"])
            self.assertGreaterEqual(len(found), 3, name)
            self.assertEqual(found, {day: [_true_marker(day)] for day in found}, name)

    def test_a_download_after_the_change_is_read_in_the_new_offset(self):
        """The cache is from before the clocks went forward and too old to serve;
        the download that replaces it is stamped in summer time."""
        f, tmp = self._forecaster(["m1", "m2"])
        wrote, now = _epoch(2027, 3, 28, 0, 10), _epoch(2027, 3, 28, 4, 0)
        old = _labels(wrote, "2027-03-28", 6, lambda _h: 0.0)
        for array in f.arrays:
            with open(os.path.join(tmp, f"openmeteo_models_{array['name']}.json"), "w",
                      encoding="utf-8") as fh:
                json.dump({"cached_time": wrote,
                           "data": {"time": [r[0] for r in old], "m1": [r[1] for r in old],
                                    "m2": [r[1] for r in old]}}, fh)
        fresh = _labels(now, "2027-03-28", 6, _marker_sun)

        def get(*_args, **_kwargs):
            reply = MagicMock()
            reply.status_code = 200
            reply.json.return_value = {"hourly": {
                "time": [r[0] for r in fresh],
                "global_tilted_irradiance_m1": [r[1] for r in fresh],
                "global_tilted_irradiance_m2": [r[1] for r in fresh]}}
            return reply
        hourly = self._read(f, now, f._fetch_model_hourly, get)
        found = self._markers(hourly["m1"])
        self.assertEqual(found, {day: [_true_marker(day)] for day in found})
        self.assertGreaterEqual(len(found), 3)

    def test_the_archive_is_read_in_the_offset_of_the_moment_it_is_fetched(self):
        f, _tmp = self._forecaster(["m1"])
        f._last_model_data_at = SUMMER_FETCH                 # a stale time from elsewhere
        f._seed_tried_at = 0.0
        f._load_accuracy_records = lambda: [{"date": "2026-12-01", "actual_kwh": 5.0}]
        f._fetch_model_history = lambda _cfg, _a, _b: {"time": ["2026-12-01T12:00"],
                                                       "m1": [500.0]}
        f._save_model_records = lambda: None
        seen = []
        real = f._add_model_rows

        def spy(totals, cfg, times, values, fetched_at=None):
            seen.append(fetched_at)
            return real(totals, cfg, times, values, fetched_at=fetched_at)
        f._add_model_rows = spy
        with patch.object(omf.time, "time", lambda: WINTER_FETCH):
            f._seed_model_records()
        self.assertEqual(seen, [WINTER_FETCH] * len(f.arrays))


class TestFactorsBelongToTheSunNotTheClock(unittest.TestCase):
    """A factor is for an hour of UTC, which is an hour of the sun's day. Keyed
    by the clock it would slide an hour at each clock change. The fixtures above
    are all in winter, where the two are the same hour and cannot be told apart."""

    SUMMER_DAY = "2026-07-01"                    # BST: the clock is an hour ahead of UTC

    def test_the_record_is_read_by_utc_hour(self):
        days = ss.tracking_days(_new_rows(self.SUMMER_DAY, {12: 1.5}, {12: 1.0}))
        self.assertEqual(days[self.SUMMER_DAY][11], (1.5, 1.0))     # noon BST is 11:00 UTC
        self.assertNotEqual(days[self.SUMMER_DAY].get(12), (1.5, 1.0))

    def test_old_rows_are_read_by_utc_hour_too(self):
        days = ss.tracking_days(_old_rows(self.SUMMER_DAY, {12: 1.5}, {13: 1.0}))
        self.assertEqual(days[self.SUMMER_DAY][11], (1.5, 1.0))

    def test_a_factor_lands_on_the_clock_hour_that_utc_hour_is_today(self):
        for day, clock_hour in ((self.SUMMER_DAY, 12), ("2026-12-01", 11)):
            bucket = {f"{day} {hour:02d}:00:00": 1000 for hour in range(8, 16)}
            shaped = ss.apply_factors(bucket, {11: 0.5})
            smallest = min(shaped, key=lambda key: shaped[key])
            self.assertEqual(smallest, f"{day} {clock_hour:02d}:00:00")
            self.assertEqual(sum(shaped.values()), sum(bucket.values()))

    def test_a_date_at_the_edge_of_the_calendar_gives_no_key(self):
        self.assertIsNone(ss.hour_start_key("0001-01-01T00:00", WINTER_FETCH))
        self.assertIsNone(ss.hour_start_key("0001-01-01T00:00", None))
        ss.utc_hour_of_key("0001-01-01 00:00:00")            # must not raise
        ss.utc_hour_of_key("9999-12-31 23:00:00")


class TestDaylightForAGridEvent(unittest.TestCase):
    """plugin._event_is_daytime decides whether a grid event may use the mode that
    lets the panels run. From the labels to the verdict, with the real forecast
    module in between: the sun is up from the start of the first hour with
    generation to the END of the last. Read at its start, the last hour was
    called dark and the panels were curtailed in it."""

    def setUp(self):
        self.f, _tmp = _forecaster(self)
        today = self.f._now_local().date()
        self.day = today.strftime("%Y-%m-%d")
        # Sun in the hours ending 09:00 to 15:00: up from 08:00 until 15:00.
        _fake_arrays(self.f, [(f"{self.day}T{hour:02d}:00", 300.0) for hour in range(9, 16)])
        self.p = plugin.Plugin.__new__(plugin.Plugin)
        self.p.logger = MagicMock()
        self.p.latest_forecast_data = self.f._fetch_all_arrays()
        self.today = today

    def _at(self, hour, minute):
        return datetime(self.today.year, self.today.month, self.today.day,
                        hour, minute, tzinfo=LONDON)

    def test_the_forecast_gives_the_hours_this_test_expects(self):
        keys = sorted(k for k, v in self.p.latest_forecast_data["_hourly_p50_today"].items()
                      if v > 0)
        self.assertEqual(keys[0], f"{self.day} 08:00:00")
        self.assertEqual(keys[-1], f"{self.day} 14:00:00")

    def test_the_last_hour_with_generation_is_daylight_to_its_end(self):
        for hour, minute in ((14, 0), (14, 5), (14, 30), (14, 59), (15, 0)):
            self.assertTrue(self.p._event_is_daytime(self._at(hour, minute)), (hour, minute))

    def test_after_the_last_hour_ends_it_is_dark(self):
        for hour, minute in ((15, 1), (15, 30), (18, 0), (23, 0)):
            self.assertFalse(self.p._event_is_daytime(self._at(hour, minute)), (hour, minute))

    def test_the_first_hour_with_generation_is_daylight_from_its_start(self):
        for hour, minute in ((8, 0), (8, 10), (8, 59), (11, 0)):
            self.assertTrue(self.p._event_is_daytime(self._at(hour, minute)), (hour, minute))
        for hour, minute in ((7, 59), (7, 0), (3, 0)):
            self.assertFalse(self.p._event_is_daytime(self._at(hour, minute)), (hour, minute))

    def test_no_forecast_is_dark(self):
        self.p.latest_forecast_data = {}
        self.assertFalse(self.p._event_is_daytime(self._at(12, 0)))
        self.assertFalse(self.p._event_is_daytime(None))


class TestAReplyThatStatesAnotherOffsetIsReported(unittest.TestCase):
    """The hours are keyed on the offset at the fetch. The reply states its own.
    A difference would put every hour out, so it is said, once a day."""

    def setUp(self):
        self.f, _tmp = _forecaster(self)                 # a winter noon: 0 expected

    def _warnings(self):
        return [c.args[0] for c in self.f.logger.warning.call_args_list]

    def test_the_expected_offset_says_nothing(self):
        self.f._check_reply_offset({"utc_offset_seconds": 0})
        self.assertEqual(self._warnings(), [])

    def test_another_offset_is_warned_of_once_a_day(self):
        self.f._check_reply_offset({"utc_offset_seconds": 3600})
        self.f._check_reply_offset({"utc_offset_seconds": 3600})
        said = self._warnings()
        self.assertEqual(len(said), 1)
        self.assertIn("60 minutes ahead of UTC", said[0])
        self.assertIn("keyed on 0", said[0])
        self.assertTrue(said[0].isascii())

    def test_a_reply_without_the_field_or_with_rubbish_says_nothing(self):
        for data in ({}, {"utc_offset_seconds": None}, {"utc_offset_seconds": "x"},
                     {"utc_offset_seconds": True}, None, []):
            self.f._check_reply_offset(data)             # must not raise
        self.assertEqual(self._warnings(), [])

    def test_in_summer_an_hour_ahead_is_the_expected_offset(self):
        july = _epoch(2026, 7, 1, 11, 0)
        with patch.object(omf.time, "time", lambda: july):
            self.f._now_local = lambda: datetime.fromtimestamp(july, tz=LONDON)
            self.f._check_reply_offset({"utc_offset_seconds": 3600})
            self.assertEqual(self._warnings(), [])
            self.f._check_reply_offset({"utc_offset_seconds": 0})
        said = self._warnings()
        self.assertEqual(len(said), 1)
        self.assertIn("0 minutes ahead of UTC", said[0])
        self.assertIn("keyed on 60", said[0])

    def test_the_model_and_archive_fetches_make_the_check_too(self):
        reply = MagicMock()
        reply.status_code = 200
        reply.json.return_value = {"utc_offset_seconds": 3600, "hourly": {"time": []}}
        self.f.blend_models = ["some_model"]
        self.f._check_reply_offset = MagicMock()
        with patch.object(omf.requests, "get", return_value=reply):
            self.f._fetch_model_array(self.f.arrays[0])
            self.assertEqual(self.f._check_reply_offset.call_count, 1)
            self.f._fetch_model_history(self.f.arrays[0], "2026-12-01", "2026-12-09")
        self.assertEqual(self.f._check_reply_offset.call_count, 2)

    def test_the_download_makes_the_check(self):
        reply = MagicMock()
        reply.status_code = 200
        reply.json.return_value = {"utc_offset_seconds": 3600, "hourly": {
            "time": ["2026-12-10T12:00"], "global_tilted_irradiance": [100.0]}}
        with patch.object(omf.requests, "get", return_value=reply):
            self.f._fetch_array(self.f.arrays[0])
        self.assertEqual(len(self._warnings()), 1)


class TestTheForecastSoFarReadsAKeyAsItsHoursStart(unittest.TestCase):
    """_forecast_kwh_between feeds the tracking ratio. A key is the hour that
    starts at it: read as the hour's end, the forecast so far runs an hour late."""

    def setUp(self):
        self.p = plugin.Plugin.__new__(plugin.Plugin)
        self.p.latest_forecast_data = {
            "biasFactor": 1.0,
            "_hourly_p50_today": {"2026-12-10 11:00:00": 0, "2026-12-10 12:00:00": 2000,
                                  "2026-12-10 13:00:00": 0}}

    def _between(self, *hhmm):
        (h0, m0), (h1, m1) = hhmm
        return self.p._forecast_kwh_between(_epoch(2026, 12, 10, h0, m0),
                                            _epoch(2026, 12, 10, h1, m1))

    def test_the_energy_is_in_the_hour_after_the_key(self):
        self.assertAlmostEqual(self._between((12, 0), (13, 0)), 2.0)
        self.assertAlmostEqual(self._between((12, 0), (12, 30)), 1.0)
        self.assertAlmostEqual(self._between((12, 45), (13, 30)), 0.5)

    def test_none_of_it_is_in_the_hour_before(self):
        self.assertEqual(self._between((11, 0), (12, 0)), 0.0)
        self.assertEqual(self._between((13, 0), (14, 0)), 0.0)

    def test_in_summer_the_key_is_still_the_clock_hour(self):
        self.p.latest_forecast_data["_hourly_p50_today"] = {"2026-07-01 12:00:00": 2000}
        noon_bst = _epoch(2026, 7, 1, 11, 0)                 # 12:00 on the clock
        self.assertAlmostEqual(self.p._forecast_kwh_between(noon_bst, noon_bst + 3600), 2.0)
        self.assertEqual(self.p._forecast_kwh_between(noon_bst - 3600, noon_bst), 0.0)


class TestTheSumsStartAgainOnTheNewKeys(unittest.TestCase):
    """On the day of the upgrade the tracking sums so far were made on the old
    keys. Kept, the ratio that scales the forecast would read high until midnight."""

    def _plugin(self, store):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = store
        p.logger = MagicMock()
        p.latest_forecast_data = {}
        p.latest_inverter_data = {}
        p.daily_energy = None
        p._day_kwh = lambda _key: 6.0
        p._forecast_kwh_between = lambda _a, _b: 0.0
        p._pv_unclipped = lambda _data: True
        p._record_pv_tracking_hour = lambda _today: None
        return p

    def test_sums_from_the_old_keys_are_dropped_once(self):
        today = plugin._local_today_str()
        p = self._plugin({"pv_track_date": today, "pv_track_actual_kwh": 6.0,
                          "pv_track_forecast_kwh": 3.0, "pv_track_ratio": 2.0,
                          "pv_track_factor": 1.3, "pv_track_clipped_min": 4.0,
                          "pv_track_last_epoch": 1.0, "pv_track_last_pv_kwh": 5.0,
                          "pv_track_last_hour": 11})
        p._update_pv_tracking()
        self.assertEqual(p.store["pv_track_hour_keys"], "start")
        self.assertEqual(p.store["pv_track_actual_kwh"], 0.0)
        self.assertEqual(p.store["pv_track_forecast_kwh"], 0.0)
        self.assertEqual(p.store["pv_track_factor"], 1.0)
        self.assertIsNone(p.store["pv_track_ratio"])
        self.assertEqual(p.store["pv_track_last_hour"], 11)      # no second row this hour
        # Sums made since are kept.
        p.store.update(pv_track_actual_kwh=2.0, pv_track_forecast_kwh=2.5)
        p._update_pv_tracking()
        self.assertEqual(p.store["pv_track_actual_kwh"], 2.0)
        self.assertEqual(p.store["pv_track_forecast_kwh"], 2.5)

    def test_a_new_day_starts_on_the_new_keys(self):
        p = self._plugin({"pv_track_date": "2026-01-01", "pv_track_actual_kwh": 6.0})
        p._update_pv_tracking()
        self.assertEqual(p.store["pv_track_hour_keys"], "start")
        self.assertEqual(p.store["pv_track_actual_kwh"], 0.0)

    SUMS = {"pv_track_actual_kwh": 3.0, "pv_track_forecast_kwh": 4.0,
            "pv_track_clipped_min": 2.0, "pv_track_last_hour": 11}

    def _through_a_restart(self, store, edit=None):
        """Save with the real saver, load with the real loader, run one tick."""
        import test_plugin_daily_energy as DE
        today = plugin._local_today_str()
        tmp = _tmpdirs.mkdtemp()

        def make(extra):
            p = DE._mk(tmp, {"today_date": today})
            p.store.update(extra)
            p.daily_energy = None
            p._day_kwh = lambda _key: 6.0
            p._forecast_kwh_between = lambda _a, _b: 0.0
            p._pv_unclipped = lambda _data: True
            p._record_pv_tracking_hour = lambda _today: None
            return p
        path = os.path.join(tmp, "accumulators.json")
        plugin.Plugin._save_accumulators_locked(make(dict(store, pv_track_date=today)), path)
        if edit:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            edit(data)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        after = make({})
        after._load_accumulators()
        after._update_pv_tracking()
        return after.store

    def test_a_restart_keeps_the_marker_and_the_sums(self):
        store = self._through_a_restart(dict(self.SUMS, pv_track_hour_keys="start"))
        self.assertEqual(store["pv_track_hour_keys"], "start")
        self.assertEqual(store["pv_track_actual_kwh"], 3.0)
        self.assertEqual(store["pv_track_forecast_kwh"], 4.0)

    def test_a_file_from_before_the_upgrade_starts_the_sums_again(self):
        store = self._through_a_restart(dict(self.SUMS, pv_track_hour_keys="start"),
                                        edit=lambda data: data.pop("pv_track_hour_keys"))
        self.assertEqual(store["pv_track_hour_keys"], "start")
        self.assertEqual(store["pv_track_actual_kwh"], 0.0)
        self.assertEqual(store["pv_track_forecast_kwh"], 0.0)


if __name__ == "__main__":
    unittest.main()
