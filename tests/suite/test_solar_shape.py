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
    rows, total, clipped = [], 0.0, 0.0
    for hour in range(24):
        rows.append({"date": day, "hour": hour, "pv_today_kwh": round(total, 3),
                     "clipped_min": round(clipped, 1), "forecast_kwh": 0.0,
                     "fc_base_kwh": (forecast_by_hour.get(hour - 1, 0.0)
                                     if hour > 0 else None)})
        total   += actual_by_hour.get(hour, 0.0)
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


def _forecaster():
    tmp = _tmpdirs.mkdtemp()
    f = omf.OpenMeteoForecast(data_dir=tmp, latitude=51.5, longitude=-0.12,
                              optimiser_file=os.path.join(tmp, "o.json"))
    f.logger = MagicMock()
    f.blend_models = []                 # no model fetch: the raw buckets stand
    return f, tmp


def _fake_arrays(f, labels_and_gti):
    f._fetch_array = lambda _cfg: list(labels_and_gti)


class TestTheForecastModule(unittest.TestCase):

    def setUp(self):
        self.f, self.tmp = _forecaster()
        self.today = self.f._now_local().strftime("%Y-%m-%d")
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
        self.assertEqual(p._base_forecast_for_hour("2026-12-10", 3), 0.0)

    def test_unknown_is_none_never_zero(self):
        good = {"hourKeys": "start", "forecastDate": "2026-12-10",
                "_hourly_base_today": {"2026-12-10 11:00:00": 1234}}
        cases = (None, {}, dict(good, hourKeys=None), dict(good, forecastDate="2026-12-09"),
                 dict(good, _hourly_base_today={}), dict(good, _hourly_base_today=None),
                 dict(good, _hourly_base_today={"2026-12-10 11:00:00": "x"}))
        for fc in cases:
            self.assertIsNone(self._plugin(fc)._base_forecast_for_hour("2026-12-10", 11), fc)
        self.assertIsNone(self._plugin(good)._base_forecast_for_hour("2026-12-10", -1))


if __name__ == "__main__":
    unittest.main()
