#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_dashboard_figures.py
# Description: Two figures that read wrong on the web pages. "Benefit today"
#              counted the night charge as money spent and nothing for it
#              sitting in the battery, so it read as a loss until late
#              afternoon. "Battery at dawn" left out tonight's planned charge,
#              so it read all but empty every winter evening. Also the battery's
#              own half-hour figures in /api/history. All fixtures are made up.
# Author:      CliveS & Claude Sonnet 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import os
import sqlite3
import sys
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import _tmpdirs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_plugin_daily_energy as DE          # noqa: E402  (stubs indigo, imports plugin)
import test_concurrency as TC                  # noqa: E402  (a plugin that answers /api/status)
import plugin                                  # noqa: E402
import octopus_api                             # noqa: E402
import flux_strategy as fs                     # noqa: E402
import forward_plan as fp                      # noqa: E402
from battery_manager import Decision           # noqa: E402
from daily_energy import DailyEnergy, local_midnight_epoch   # noqa: E402

TODAY     = "2026-12-10"
YESTERDAY = "2026-12-09"
CAPACITY  = 40.0                     # a round made-up battery
PRICE_P   = 20.0                     # one price all day
STORED_P  = PRICE_P / 0.948          # what a kWh in the battery is worth
UTC       = timezone.utc
LONDON    = ZoneInfo("Europe/London")
NEXT_DAWN = plugin.BatteryManager.__dict__["next_dawn"]     # the real one, under _first_sun


def _anchor(p, day, soc, after_midnight_s=30.0):
    p.daily_energy.set_anchor(day, {}, soc_pct=soc,
                              captured_at=local_midnight_epoch(day) + after_midnight_s)


def _half_hours(folder, rows):
    """A half-hour store holding `rows` of (slot_start, battery % at its start)."""
    con = sqlite3.connect(os.path.join(folder, "energy_timeseries.db"))
    con.execute("""CREATE TABLE halfhourly (id INTEGER PRIMARY KEY AUTOINCREMENT,
        slot_start TEXT, slot_end TEXT, grid_import_kwh REAL, grid_export_kwh REAL,
        pv_kwh REAL, home_kwh REAL, battery_soc_start_pct REAL,
        battery_soc_end_pct REAL, manager_action TEXT, battery_charge_kwh REAL,
        battery_discharge_kwh REAL)""")
    for start, soc in rows:
        end = (datetime.fromisoformat(start) + timedelta(minutes=30)).isoformat()
        con.execute("""INSERT INTO halfhourly (slot_start, slot_end, grid_import_kwh,
            grid_export_kwh, pv_kwh, home_kwh, battery_soc_start_pct,
            battery_soc_end_pct, manager_action) VALUES (?,?,0,0,0,0,?,?,'')""",
                    (start, end, soc, soc))
    con.commit()
    con.close()


def _status_plugin(soc_now=75.0, midnight_soc=25.0, home=5.0, imported=30.0, exported=0.0):
    """A plugin at some time today: 30 kWh bought, most of it into the battery."""
    with patch.dict(TC.DATA, {"dir": _tmpdirs.mkdtemp()}):
        p = TC._mk_plugin()
    p.pluginPrefs = {"batteryCapacityKwh": "40"}
    p.daily_energy = DailyEnergy()
    if midnight_soc is not None:
        _anchor(p, TODAY, midnight_soc)
    p.latest_inverter_data = {} if soc_now is None else {"batterySoc": soc_now}
    p.latest_rates_data = {
        "tariff_info": {"tariff_key": octopus_api.TARIFF_FLEXIBLE},
        octopus_api.TARIFF_FLEXIBLE: {"today_p": PRICE_P},
    }
    p.store.update({"home_daily_kwh": home, "grid_import_daily_kwh": imported,
                    "grid_export_daily_kwh": exported, "pv_daily_kwh": 0.0})
    return p


def _status(p):
    with patch.object(plugin, "_local_today_str", return_value=TODAY):
        return p.get_dashboard_data()


class TestBenefitToday(unittest.TestCase):

    def test_the_night_charge_is_not_shown_as_a_loss(self):
        today = _status(_status_plugin())["economics"]["today"]
        # grid only 5 x 20p = 1.00, bought 30 x 20p = 6.00, battery up 20 kWh
        self.assertEqual(today["solar_benefit_gbp"], -0.78)
        self.assertEqual(today["benefit_without_battery_gbp"], -5.00)
        self.assertEqual(today["battery_change_kwh"], 20.0)
        self.assertEqual(today["battery_change_rate_p"], round(STORED_P, 2))
        self.assertEqual(today["battery_change_gbp"], round(20 * STORED_P / 100, 2))

    def test_a_battery_run_down_counts_against_the_day(self):
        p = _status_plugin(soc_now=30.0, midnight_soc=80.0, home=20.0, imported=0.0)
        today = _status(p)["economics"]["today"]
        self.assertEqual(today["solar_benefit_gbp"], -0.22)      # 4.00 - 4.22
        self.assertEqual(today["battery_change_kwh"], -20.0)
        self.assertEqual(today["battery_change_gbp"], -4.22)

    def _unknown(self, p):
        today = _status(p)["economics"]["today"]
        self.assertIsNone(today["solar_benefit_gbp"])
        return today

    def test_an_unknown_battery_at_midnight_gives_no_benefit(self):
        today = self._unknown(_status_plugin(midnight_soc=None))
        self.assertEqual(today["benefit_without_battery_gbp"], -5.00)
        self.assertIsNone(today["battery_change_kwh"])
        self.assertIsNone(today["battery_change_gbp"])

    def test_an_unknown_battery_now_gives_no_benefit(self):
        self._unknown(_status_plugin(soc_now=None))

    def test_a_reading_from_hours_after_midnight_is_not_the_midnight_level(self):
        p = _status_plugin(midnight_soc=None)
        _anchor(p, TODAY, 90.0, after_midnight_s=3 * 3600)
        self._unknown(p)

    def test_the_first_half_hour_row_stands_in_for_a_missing_reading(self):
        p = _status_plugin(midnight_soc=None)
        _half_hours(p.data_dir, [(f"{YESTERDAY}T23:30:00", 60.0), (f"{TODAY}T00:02:00", 25.0),
                                 (f"{TODAY}T00:32:00", 26.0)])
        self.assertEqual(_status(p)["economics"]["today"]["battery_change_kwh"], 20.0)

    def test_it_is_the_level_the_row_starts_with(self):
        p = _status_plugin(midnight_soc=None)
        _half_hours(p.data_dir, [(f"{TODAY}T00:02:00", 25.0)])
        with sqlite3.connect(os.path.join(p.data_dir, "energy_timeseries.db")) as con:
            con.execute("UPDATE halfhourly SET battery_soc_end_pct = 60.0")
        self.assertEqual(_status(p)["economics"]["today"]["battery_change_kwh"], 20.0)

    def test_a_half_hour_row_that_starts_late_is_not_used(self):
        p = _status_plugin(midnight_soc=None)
        _half_hours(p.data_dir, [(f"{TODAY}T00:36:00", 25.0)])
        self._unknown(p)

    def test_a_fault_working_out_the_battery_leaves_a_blank_and_the_page_up(self):
        p = _status_plugin()
        p.logger = MagicMock()
        p._midnight_soc_pct = MagicMock(side_effect=RuntimeError("boom"))
        today = self._unknown(p)
        self.assertEqual(today["benefit_without_battery_gbp"], -5.00)
        self.assertIsNone(today["battery_change_kwh"])
        said = " ".join(c[0][0] for c in p.logger.warning.call_args_list)
        self.assertIn("today could not be worked out", said)

    def test_a_price_below_nothing_puts_no_value_on_the_battery(self):
        change = plugin.Economics.battery_change(25.0, 75.0, 40.0, -2.0)
        self.assertEqual(change["battery_change_kwh"], 20.0)
        self.assertIsNone(change["battery_change_gbp"])
        self.assertIsNone(change["battery_change_rate_p"])
        self.assertEqual(plugin.Economics.battery_change(25.0, 75.0, 40.0, 0.0)
                         ["battery_change_gbp"], 0.0)

    def test_today_is_priced_as_today(self):
        # with the published prices not read yet, only today has a price to use
        p = _status_plugin()
        p._cheapest_import_rate_p = MagicMock(return_value=PRICE_P)
        _status(p)
        asked = [c[0] for c in p._cheapest_import_rate_p.call_args_list if c[0][0] == TODAY]
        self.assertEqual([a[2] for a in asked], [True])

    def test_money_for_part_of_a_day_is_not_added_to_a_whole_days_battery(self):
        p = _status_plugin()
        p.daily_energy.anchors[TODAY]["sources"]["gridImport"] = "late"
        today = self._unknown(p)
        self.assertEqual(today["battery_change_kwh"], 20.0)


class TestTheCheapestPrice(unittest.TestCase):
    """What a kWh in the battery is worth: the cheapest price of the day."""

    def _plugin(self, key):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.latest_rates_data = {"tariff_info": {"tariff_key": key},
                               key: {"today_p": 33.0, "cheap_p": 9.0}}
        p.store = {}
        return p

    @staticmethod
    def _spans(day, prices=((0, 2, 30.0), (2, 5, 15.0), (5, 24, 30.0))):
        tz = plugin._london_tz()
        out = []
        for h0, h1, price in prices:
            end = (fs._wall(tz, day + timedelta(days=1), fs.time(0, 0)) if h1 == 24
                   else fs._wall(tz, day, fs.time(h1, 0)))
            out.append(fs.RateSpan(start=fs._wall(tz, day, fs.time(h0, 0)), end=end, p=price))
        return out

    def _banded(self, spans):
        p = self._plugin(octopus_api.TARIFF_FLUX)
        p.store["flux_account_evidence"] = {"import": {"tariff_key": "flux"}}
        p._flux_rate_spans = MagicMock(return_value=spans)
        p._flux_planning_spans = MagicMock(return_value=spans)
        return p

    def test_banded_prices_give_the_days_lowest_on_the_clock_change_days_too(self):
        for day in (date(2026, 12, 10), date(2026, 10, 25), date(2027, 3, 28)):
            p = self._banded(self._spans(day))
            self.assertEqual(p._cheapest_import_rate_p(day.isoformat(), 33.0, False), 15.0, day)

    def test_a_day_with_hours_missing_from_the_prices_is_not_priced_from_them(self):
        day = date(2026, 12, 10)
        p = self._banded(self._spans(day, ((5, 24, 30.0),)))
        self.assertIsNone(p._cheapest_import_rate_p(day.isoformat(), 33.0, False))

    def test_before_the_prices_are_read_the_tariffs_cheap_price_is_used_today_only(self):
        p = self._banded([])
        self.assertEqual(p._cheapest_import_rate_p(TODAY, 33.0, True), 9.0)
        self.assertIsNone(p._cheapest_import_rate_p(YESTERDAY, 33.0, False))

    def test_half_hourly_prices_give_todays_lowest(self):
        p = self._plugin(octopus_api.TARIFF_AGILE)
        p.latest_rates_data["agile_slots"] = [
            (datetime(2026, 12, 9, 23, 30, tzinfo=UTC), -2.0),     # yesterday
            (datetime(2026, 12, 10, 2, 0, tzinfo=UTC), 7.5),
            (datetime(2026, 12, 10, 17, 0, tzinfo=UTC), 41.0)]
        self.assertEqual(p._cheapest_import_rate_p(TODAY, 33.0, True), 7.5)

    def test_one_price_a_day_is_that_price(self):
        for key in (octopus_api.TARIFF_FLEXIBLE, octopus_api.TARIFF_TRACKER):
            self.assertEqual(self._plugin(key)._cheapest_import_rate_p(TODAY, 24.0, True), 24.0)

    def test_an_unknown_tariff_has_no_price(self):
        p = self._plugin(octopus_api.TARIFF_UNKNOWN)
        self.assertIsNone(p._cheapest_import_rate_p(TODAY, 24.0, True))


class TestMidnightReading(unittest.TestCase):

    def test_the_reading_carries_its_own_time_and_survives_a_restart(self):
        de = DailyEnergy()
        midnight = local_midnight_epoch(TODAY)
        de.observe({"pv": 100.0}, midnight - 60, YESTERDAY, soc_pct=44.0)
        de.observe({"pv": 100.0}, midnight + 20, TODAY, soc_pct=45.0)
        self.assertEqual(de.soc_at_midnight(TODAY), 45.0)
        again = DailyEnergy.from_dict(json.loads(json.dumps(de.to_dict())))
        self.assertEqual(again.soc_at_midnight(TODAY), 45.0)

    def test_a_level_filled_in_later_is_not_called_the_midnight_level(self):
        de = DailyEnergy()
        midnight = local_midnight_epoch(TODAY)
        de.observe({"pv": 100.0}, midnight - 60, YESTERDAY, soc_pct=44.0)
        de.observe({"pv": 100.0}, midnight + 20, TODAY)          # no battery figure
        de.observe({"pv": 100.0}, midnight + 7200, TODAY, soc_pct=90.0)
        self.assertIsNone(de.soc_at_midnight(TODAY))
        # nor after a restart: the reading's own time is saved with it
        again = DailyEnergy.from_dict(json.loads(json.dumps(de.to_dict())))
        self.assertEqual(again.anchors[TODAY]["soc_pct"], 90.0)
        self.assertIsNone(again.soc_at_midnight(TODAY))


class TestYesterdayAndTheSavedDay(unittest.TestCase):

    def _plugin(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.pluginPrefs = {"batteryCapacityKwh": "40"}
        p.latest_rates_data = {
            "tariff_info": {"tariff_key": octopus_api.TARIFF_FLEXIBLE},
            octopus_api.TARIFF_FLEXIBLE: {"today_p": PRICE_P}}
        return p

    def _write(self, p):
        with patch.object(plugin, "log"):
            p._write_daily_history(DE.D1)
        with open(os.path.join(p.data_dir, "daily_history.json"), encoding="utf-8") as fh:
            return json.load(fh)[-1]

    def test_the_finished_day_saves_what_its_battery_did(self):
        p = self._plugin()
        _anchor(p, DE.D1, 25.0)
        _anchor(p, DE.D2, 75.0)
        p._cheapest_import_rate_p = MagicMock(return_value=PRICE_P)
        row = self._write(p)
        self.assertEqual(row.get("battery_start_pct"), 25.0)
        self.assertEqual(row.get("battery_end_pct"), 75.0)
        self.assertEqual(row.get("battery_change_kwh"), 20.0)
        self.assertEqual(row.get("battery_change_gbp"), 4.22)
        self.assertEqual(row.get("battery_change_rate_p"), round(STORED_P, 2))

    def test_a_midnight_with_no_reading_saves_blanks_and_still_saves_the_day(self):
        p = self._plugin()
        _anchor(p, DE.D1, 25.0)
        row = self._write(p)
        self.assertEqual(row["date"], DE.D1)
        self.assertIn("battery_change_gbp", row)
        self.assertIsNone(row["battery_change_gbp"])
        self.assertIsNone(row["battery_end_pct"])

    def test_a_fault_working_out_the_battery_never_loses_the_day(self):
        p = self._plugin()
        p._midnight_soc_pct = MagicMock(side_effect=RuntimeError("boom"))
        self.assertEqual(self._write(p)["date"], DE.D1)

    def _yesterday(self, p, **extra):
        row = {"date": YESTERDAY, "home_kwh": 20.0, "grid_import_kwh": 0.0,
               "grid_export_kwh": 0.0, "rate_today_p": PRICE_P}
        row.update(extra)
        with open(os.path.join(p.data_dir, "daily_history.json"), "w", encoding="utf-8") as fh:
            json.dump([row], fh)
        with patch.object(plugin, "_local_today_str", return_value=TODAY), \
                patch.object(plugin, "_london_today", return_value=date(2026, 12, 10)):
            card, day = p._yesterday_economics(12.0, PRICE_P, finish=p._with_row_battery)
        self.assertEqual(day, YESTERDAY)
        return card

    def test_yesterday_reads_the_figures_saved_with_the_day(self):
        card = self._yesterday(self._plugin(), battery_change_kwh=-10.0,
                               battery_change_gbp=-2.11, battery_change_rate_p=21.1)
        self.assertEqual(card["benefit_without_battery_gbp"], 4.00)
        self.assertEqual(card["battery_change_kwh"], -10.0)
        self.assertEqual(card["solar_benefit_gbp"], 1.89)

    def test_a_row_without_them_is_worked_from_the_two_midnights(self):
        p = self._plugin()
        _anchor(p, YESTERDAY, 25.0)
        _anchor(p, TODAY, 75.0)
        p._cheapest_import_rate_p = MagicMock(return_value=PRICE_P)
        self.assertEqual(self._yesterday(p)["solar_benefit_gbp"], 8.22)

    def test_a_fault_over_yesterdays_battery_leaves_a_blank_and_the_page_up(self):
        p = _status_plugin()
        p.logger = MagicMock()
        with open(os.path.join(p.data_dir, "daily_history.json"), "w", encoding="utf-8") as fh:
            json.dump([{"date": YESTERDAY, "home_kwh": 20.0, "grid_import_kwh": 0.0,
                        "grid_export_kwh": 0.0, "rate_today_p": PRICE_P}], fh)
        p._with_row_battery = MagicMock(side_effect=RuntimeError("boom"))
        with patch.object(plugin, "_london_today", return_value=date(2026, 12, 10)):
            card = _status(p)["economics"]["yesterday"]
        self.assertIsNone(card["solar_benefit_gbp"])
        self.assertEqual(card["benefit_without_battery_gbp"], 4.00)
        self.assertIn("yesterday could not be worked out", p.logger.warning.call_args[0][0])

    def test_yesterday_is_unknown_without_both_midnights(self):
        p = self._plugin()
        _anchor(p, YESTERDAY, 25.0)
        card = self._yesterday(p)
        self.assertIsNone(card["solar_benefit_gbp"])
        self.assertEqual(card["benefit_without_battery_gbp"], 4.00)

    def test_period_totals_do_not_count_the_battery(self):
        p = self._plugin()
        rows = [{"date": f"2026-12-{d:02d}", "home_kwh": 20.0, "grid_import_kwh": 5.0,
                 "grid_export_kwh": 2.0, "rate_today_p": PRICE_P} for d in range(1, 10)]
        path = os.path.join(p.data_dir, "daily_history.json")

        def _totals():
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(rows, fh)
            return (p._period_economics_summary(12.0, PRICE_P),
                    p._calendar_months_summary(12.0, PRICE_P))

        before = _totals()
        for row in rows:
            row.update(battery_change_kwh=-20.0, battery_change_gbp=-4.22,
                       battery_change_rate_p=21.1, battery_start_pct=80.0,
                       battery_end_pct=30.0)
        self.assertEqual(_totals(), before)


def _z(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _payload(made, levels, buys=None, first=None, **extra):
    """A published plan: half-hour slots from `made` through the levels given."""
    first = first or made
    slots = []
    for i in range(len(levels) - 1):
        start = first + timedelta(minutes=30 * i)
        slots.append({"start": _z(start), "end": _z(start + timedelta(minutes=30)),
                      "local": start.astimezone(LONDON).strftime("%Y-%m-%d %H:%M"),
                      "socStartPct": levels[i], "socEndPct": levels[i + 1],
                      "importKwh": (buys or {}).get(i, 0.0)})
    out = {"available": True, "heldBecause": "", "madeAt": _z(made),
           "reservePct": 15.0, "slots": slots}
    out.update(extra)
    return out


class TestPlanAtSunrise(unittest.TestCase):
    NOW = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)

    def test_the_level_is_read_part_way_through_a_half_hour(self):
        found = fp.at_sunrise(_payload(self.NOW, [50.0, 80.0, 70.0]), self.NOW,
                              self.NOW + timedelta(minutes=40))
        self.assertAlmostEqual(found["soc_pct"], 80.0 - 10.0 / 3)
        self.assertFalse(found["after_charge"])
        self.assertTrue(found["viable"])

    def test_a_charge_before_sunrise_is_noted_and_one_after_it_is_not(self):
        levels = [50.0, 80.0, 79.0, 78.0, 90.0]
        sunrise = self.NOW + timedelta(minutes=45)
        self.assertTrue(fp.at_sunrise(_payload(self.NOW, levels, {0: 9.0}),
                                      self.NOW, sunrise)["after_charge"])
        self.assertFalse(fp.at_sunrise(_payload(self.NOW, levels, {3: 9.0}),
                                       self.NOW, sunrise)["after_charge"])

    def test_only_a_fill_in_the_cheap_hours_is_the_night_charge(self):
        sunrise = timedelta(hours=16)

        def _charged(made, slot, levels):
            plan = _payload(made, levels + [levels[-1]] * 40, {slot: 9.0})
            return fp.at_sunrise(plan, made, made + sunrise)["after_charge"]

        night = datetime(2026, 12, 10, 1, 30, tzinfo=UTC)
        self.assertFalse(_charged(night, 0, [40.0, 80.0]))              # 1:30am
        self.assertTrue(_charged(night, 1, [40.0, 40.0, 80.0]))         # 2am
        self.assertTrue(_charged(night, 6, [40.0] * 7 + [80.0]))        # 4:30am
        self.assertFalse(_charged(night, 7, [40.0] * 8 + [80.0]))       # 5am
        # a free hour at lunchtime, and a held battery with the house on the grid
        self.assertFalse(_charged(datetime(2026, 12, 10, 13, 0, tzinfo=UTC), 0, [40.0, 80.0]))
        self.assertFalse(_charged(night, 1, [40.0, 40.0, 40.0]))
        # 2am by the house's clock is 1am UTC in summer
        self.assertTrue(_charged(datetime(2027, 6, 10, 1, 0, tzinfo=UTC), 0, [40.0, 80.0]))
        self.assertFalse(_charged(datetime(2027, 6, 10, 4, 0, tzinfo=UTC), 0, [40.0, 80.0]))

    def test_half_hours_already_over_do_not_count(self):
        # the plan dipped below the reserve half an hour ago; the battery is well above it now
        plan = _payload(self.NOW - timedelta(minutes=14), [60.0, 10.0, 60.0, 60.0],
                        first=self.NOW - timedelta(minutes=60))
        found = fp.at_sunrise(plan, self.NOW, self.NOW + timedelta(minutes=20))
        self.assertEqual((found["soc_pct"], found["viable"]), (60.0, True))

    def test_the_level_now_counts_towards_the_lowest(self):
        found = fp.at_sunrise(_payload(self.NOW, [15.0, 60.0, 60.0]), self.NOW,
                              self.NOW + timedelta(minutes=40))
        self.assertEqual((found["soc_pct"], found["viable"]), (60.0, False))

    def test_a_gap_in_the_plan_at_sunrise_is_no_answer(self):
        plan = _payload(self.NOW, [60.0, 60.0, 60.0, 60.0])
        del plan["slots"][1]
        self.assertIsNone(fp.at_sunrise(plan, self.NOW, self.NOW + timedelta(minutes=40)))
        self.assertIsNotNone(fp.at_sunrise(plan, self.NOW, self.NOW + timedelta(minutes=70)))

    def test_touching_the_reserve_on_the_way_is_not_viable_even_if_refilled(self):
        found = fp.at_sunrise(_payload(self.NOW, [20.0, 15.0, 60.0], {1: 12.0}),
                              self.NOW, self.NOW + timedelta(minutes=60))
        self.assertEqual(found["soc_pct"], 60.0)
        self.assertFalse(found["viable"])

    def test_stopping_at_the_half_held_back_after_a_power_cut_is_not_running_out(self):
        """22-12-2026: a cut at 11:32am lifted the plan's floor to 50% for four hours. The
        evening came down to it, and the page said the battery would not last."""
        sunrise = self.NOW + timedelta(minutes=80)
        held = _payload(self.NOW, [52.0, 50.0, 60.0, 60.0], {1: 4.0},
                        reservePct=50.0, ownReservePct=15.0)
        self.assertIs(fp.at_sunrise(held, self.NOW, sunrise)["viable"], True)
        self.assertIs(fp.at_sunrise(dict(held, ownReservePct=50.0), self.NOW, sunrise)["viable"], False)
        # a plan file from an older version has only the one figure
        older = dict(held)
        del older["ownReservePct"]
        self.assertIs(fp.at_sunrise(older, self.NOW, sunrise)["viable"], False)

    def test_a_plan_that_cannot_answer_gives_nothing(self):
        sunrise = self.NOW + timedelta(minutes=40)
        good = _payload(self.NOW, [50.0, 60.0, 70.0])
        self.assertIsNotNone(fp.at_sunrise(good, self.NOW, sunrise))
        self.assertIsNotNone(fp.at_sunrise(good, self.NOW + timedelta(seconds=900), sunrise))
        for bad in (None, {}, dict(good, available=False), dict(good, heldBecause="no reading"),
                    dict(good, madeAt=_z(self.NOW - timedelta(seconds=901))),
                    dict(good, slots=good["slots"][:1]),                  # stops short
                    dict(good, slots=[])):
            self.assertIsNone(fp.at_sunrise(bad, self.NOW, sunrise), bad)

    def test_sunrise_is_found_to_the_minute_and_is_always_the_next_one(self):
        # 51.5 N on the meridian: about 08:04 UTC at midwinter, 03:43 at midsummer
        winter = fp.next_sunrise(datetime(2026, 12, 21, 0, 0, tzinfo=UTC), 51.5, 0.0)
        summer = fp.next_sunrise(datetime(2027, 6, 21, 0, 0, tzinfo=UTC), 51.5, 0.0)
        self.assertLess(abs((winter - datetime(2026, 12, 21, 8, 4, tzinfo=UTC)).total_seconds()), 150)
        self.assertLess(abs((summer - datetime(2027, 6, 21, 3, 43, tzinfo=UTC)).total_seconds()), 150)
        before = fp.next_sunrise(winter - timedelta(seconds=30), 51.5, 0.0)
        self.assertLess(abs((before - winter).total_seconds()), 3)
        after = fp.next_sunrise(winter + timedelta(seconds=30), 51.5, 0.0)
        self.assertGreater(after - winter, timedelta(hours=23))

    def test_no_sunrise_in_the_polar_night(self):
        self.assertIsNone(fp.next_sunrise(datetime(2026, 12, 21, tzinfo=UTC), 80.0, 0.0))


class TestDawnOnTheStatusReply(unittest.TestCase):

    def _plugin(self, manager_kwh=0.3, manager_viable=False):
        p = _status_plugin()
        p.forecast = MagicMock()
        p.forecast.latitude, p.forecast.longitude = 51.5, 0.0
        # the manager's dawn (first useful sun) an hour after the sunrise below
        self._first_sun(p, hours=11)
        p.latest_decision = Decision(action="self_consumption", reason="made up",
                                     soc_at_dawn_kwh=manager_kwh, dawn_viable=manager_viable)
        return p

    @staticmethod
    def _plan(minutes_old=0.0, level=90.0, **extra):
        made = datetime.now(UTC) - timedelta(minutes=minutes_old)
        made = made.replace(microsecond=0)
        plan = _payload(made, [level - 30.0] * 3 + [level] * 97, {2: 20.0}, **extra)
        for slot in plan["slots"]:              # whatever the time of day the suite runs
            slot["local"] = "2026-12-10 12:00"
        plan["slots"][2]["local"] = "2026-12-10 02:00"
        return plan

    def setUp(self):
        # Sunrise ten hours off, whatever the time of day the suite runs.
        patcher = patch.object(
            fp, "next_sunrise", create=True,
            side_effect=lambda after, lat, lon: after.replace(microsecond=0) + timedelta(hours=10))
        self.sunrise = patcher.start()
        self.addCleanup(patcher.stop)

    def _decision(self, p):
        return _status(p)["decision"]

    def _first_sun(self, p, **hours_from_now):
        """The dawns the manager goes by, whatever the time of day the suite runs.

        Which dawn is the next one for a forecast is next_dawn's own work, tested
        with its clock pinned in test_dull_day_dawn.py.
        """
        now   = datetime.now(UTC)
        dawns = [now + timedelta(hours=h) for h in hours_from_now.values()]
        p.latest_forecast_data = {"_dawn_times": {"made up": dawns[0]}}
        patcher = patch.object(plugin.BatteryManager, "next_dawn",
                               side_effect=lambda after, *_: min(d for d in dawns if d > after))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_plan_is_quoted_with_its_charge_counted(self):
        p = self._plugin()
        p._forward_plan_payload = self._plan()
        got = self._decision(p)
        self.assertEqual(got["soc_at_dawn_kwh"], 36.0)
        self.assertEqual(got["soc_at_dawn_pct"], 90.0)
        self.assertEqual(got["soc_at_dawn_basis"], "plan")
        self.assertIs(got["soc_at_dawn_after_charge"], True)
        self.assertIs(got["dawn_viable"], True)
        when = datetime.fromisoformat(got["dawn_at"].replace("Z", "+00:00"))
        self.assertLess(abs((when - datetime.now(UTC)) - timedelta(hours=10)),
                        timedelta(seconds=10))
        self.assertEqual(self.sunrise.call_args[0][1:], (51.5, 0.0))
        # the manager's own decision is untouched
        self.assertEqual(p.latest_decision.soc_at_dawn_kwh, 0.3)
        self.assertIs(p.latest_decision.dawn_viable, False)

    def _no_charge(self, p):
        got = self._decision(p)
        self.assertEqual(got["soc_at_dawn_kwh"], 0.3)
        self.assertEqual(got.get("soc_at_dawn_pct"), 0.8)
        self.assertEqual(got.get("soc_at_dawn_basis"), "no-charge")
        self.assertIs(got.get("soc_at_dawn_after_charge"), False)
        # with tonight's charge left out there is no verdict, and never a "no"
        self.assertIsNone(got["dawn_viable"])

    def test_without_a_usable_plan_the_managers_figure_stands_and_says_so(self):
        for plan in (None, self._plan(minutes_old=20),
                     self._plan(heldBecause="no reading"),
                     dict(self._plan(), slots=self._plan()["slots"][:1])):
            p = self._plugin()
            p._forward_plan_payload = plan
            self._no_charge(p)

    def test_without_coordinates_there_is_no_sunrise_and_so_no_figure_for_it(self):
        p = self._plugin()
        p.forecast = None
        p._forward_plan_payload = self._plan()
        self._blank(self._decision(p))

    def _blank(self, got):
        for key in ("dawn_at", "soc_at_dawn_kwh", "soc_at_dawn_pct", "soc_at_dawn_basis",
                    "soc_at_dawn_after_charge", "dawn_viable"):
            self.assertIn(key, got)
            self.assertIsNone(got[key], key)

    def test_a_fault_working_it_out_leaves_it_blank_and_the_page_up(self):
        p = self._plugin()
        p.logger = MagicMock()
        self.sunrise.side_effect = RuntimeError("boom")
        self._blank(self._decision(p))
        self._blank(self._decision(p))
        self.assertEqual(p.logger.warning.call_count, 1)        # said once
        self.assertIn("The battery at sunrise", p.logger.warning.call_args[0][0])
        self.sunrise.side_effect = lambda after, lat, lon: after + timedelta(hours=10)
        p._forward_plan_payload = self._plan()
        self.assertEqual(self._decision(p)["soc_at_dawn_basis"], "plan")
        self.sunrise.side_effect = RuntimeError("boom again")
        self._blank(self._decision(p))
        self.assertEqual(p.logger.warning.call_count, 2)        # it had worked in between

    def _on_flux(self, now, sunrise):
        """_sale_before with the strategy on, at a London clock time."""
        p = self._plugin()
        p.pluginPrefs.update(fluxEnabled=True, fluxCommissioned=True)
        return p._sale_before(sunrise.astimezone(UTC), now.astimezone(UTC))

    def test_the_evening_sale_before_that_sunrise(self):
        def _at(day, hour, minute=0, month=12, year=2026):
            return datetime(year, month, day, hour, minute, tzinfo=LONDON)

        tomorrow = _at(11, 8, 20)
        for hour, minute, sale in ((8, 30, True), (10, 5, True), (15, 59, True),
                                   (18, 59, True), (19, 0, False), (23, 30, False)):
            self.assertIs(self._on_flux(_at(10, hour, minute), tomorrow), sale, (hour, minute))
        # after midnight the next sunrise comes before the next sale
        self.assertIs(self._on_flux(_at(11, 3), tomorrow), False)
        # by the house's clock in summer: 6:30pm is 5:30pm UTC
        self.assertIs(self._on_flux(_at(10, 18, 30, 6, 2027), _at(11, 4, 40, 6, 2027)), True)
        self.assertIs(self._on_flux(_at(10, 19, 1, 6, 2027), _at(11, 4, 40, 6, 2027)), False)
        # no strategy, no sale
        self.assertIs(self._plugin()._sale_before(tomorrow, _at(10, 10)), False)

    def test_with_the_evening_sale_to_come_it_is_not_known_yet(self):
        # 15 December, 10:05am: the manager said 27% and "yes", and by 7pm it said 1%
        p = self._plugin(manager_kwh=12.4, manager_viable=True)
        self.assertIs(self._decision(p)["dawn_viable"], True)
        with patch.object(type(p), "_sale_before", return_value=True):
            got = self._decision(p)
            self.assertEqual(got["soc_at_dawn_basis"], "no-charge")
            for key in ("soc_at_dawn_kwh", "soc_at_dawn_pct", "soc_at_dawn_after_charge",
                        "dawn_viable"):
                self.assertIsNone(got[key], key)
            # a plan that reaches the sunrise has the sale in it
            p._forward_plan_payload = self._plan()
            self.assertEqual(self._decision(p)["soc_at_dawn_kwh"], 36.0)

    def _verdict(self, kwh, floor_pct=15.0, manager_viable=True):
        p = self._plugin(manager_kwh=kwh, manager_viable=manager_viable)
        p._policy_discharge_floor_pct = lambda dispatch_event=None: floor_pct
        got = self._decision(p)
        self.assertEqual(got["soc_at_dawn_basis"], "no-charge")
        return got["dawn_viable"]

    def test_lasting_with_nothing_bought_is_a_yes_whatever_the_manager_said(self):
        # 12.4 of 40 kWh is 31%, well above a 15% reserve
        self.assertIs(self._verdict(12.4, manager_viable=False), True)
        self.assertIs(self._verdict(12.4, manager_viable=True), True)

    def test_not_lasting_without_the_charge_is_not_known_never_no(self):
        for manager_viable in (True, False):
            self.assertIsNone(self._verdict(2.8, manager_viable=manager_viable))
            self.assertIsNone(self._verdict(6.0, manager_viable=manager_viable))   # on it
        self.assertIs(self._verdict(6.02), True)                                   # just over

    def test_the_reserve_is_the_one_the_plugin_holds_the_battery_to(self):
        self.assertIsNone(self._verdict(5.0, floor_pct=15.0))       # 12.5%
        self.assertIs(self._verdict(5.0, floor_pct=10.0), True)

    def test_between_sunrise_and_first_sun_the_managers_figure_is_not_quoted(self):
        # the next sunrise is tomorrow's, but the manager still projects to the
        # first useful sun of this morning, an hour off: that is today's level
        p = self._plugin(manager_kwh=30.0, manager_viable=True)
        self.sunrise.side_effect = lambda after, lat, lon: after + timedelta(hours=22)
        self._first_sun(p, today=1, tomorrow=25)
        got = self._decision(p)
        for key in ("soc_at_dawn_kwh", "soc_at_dawn_pct",
                    "soc_at_dawn_after_charge", "dawn_viable"):
            self.assertIsNone(got[key], key)
        # a basis with no figure is "not known yet"; no basis would be a dash
        self.assertEqual(got["soc_at_dawn_basis"], "no-charge")
        self.assertIsNotNone(got["dawn_at"])
        # the plan, when it reaches that sunrise, is still quoted
        p._forward_plan_payload = self._plan()
        self.sunrise.side_effect = lambda after, lat, lon: after + timedelta(hours=10)
        self.assertEqual(self._decision(p)["soc_at_dawn_basis"], "plan")

    def _quoted(self, sunrise_h, **first_sun_h):
        """Whether the manager's figure is given for a sunrise that far off."""
        p = self._plugin(manager_kwh=12.4)
        self.sunrise.side_effect = lambda after, lat, lon: after + timedelta(hours=sunrise_h)
        self._first_sun(p, **first_sun_h)
        got = self._decision(p)
        self.assertEqual(got["soc_at_dawn_basis"], "no-charge")
        return got["soc_at_dawn_kwh"] is not None

    def test_the_managers_figure_must_run_to_the_dawn_after_that_sunrise(self):
        self.assertTrue(self._quoted(0.2, today=1.5))                    # before sunrise
        self.assertTrue(self._quoted(22, tomorrow=23.5))                 # in the evening
        self.assertFalse(self._quoted(10, two_days_off=35))              # a dull day ahead
        # first sun a minute ago: the decision in hand may be from before it
        self.assertFalse(self._quoted(22, today=-1 / 60, tomorrow=23.5))
        self.assertTrue(self._quoted(22, today=-10 / 60, tomorrow=23.5))

    def test_with_no_forecast_dawn_the_managers_own_fallback_is_judged(self):
        p = self._plugin()
        p.latest_forecast_data = {}
        self.sunrise.side_effect = lambda after, lat, lon: after + timedelta(hours=22)
        for hours, quoted in ((1, False), (21, True)):
            with patch.object(plugin.BatteryManager, "next_dawn", NEXT_DAWN), \
                 patch.object(plugin.BatteryManager, "_fallback_dawn",
                              side_effect=lambda now, local: now + timedelta(hours=hours)):
                got = self._decision(p)
                self.assertEqual(got["soc_at_dawn_kwh"] is not None, quoted, hours)
                self.assertEqual(got["soc_at_dawn_basis"], "no-charge", hours)

    def test_a_paused_manager_shows_nothing_rather_than_an_old_plan(self):
        p = self._plugin()
        p._forward_plan_payload = self._plan()
        p.store["manager_paused"] = True
        p.store["dawn_forecast_held"] = True
        got = self._decision(p)
        for key in ("soc_at_dawn_kwh", "soc_at_dawn_pct", "soc_at_dawn_basis",
                    "soc_at_dawn_after_charge", "dawn_viable"):
            self.assertIsNone(got[key], key)


class TestHistorySlots(unittest.TestCase):

    def test_the_batterys_own_half_hours_are_published(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.data_dir = _tmpdirs.mkdtemp()
        p.logger = MagicMock()
        start = datetime.fromtimestamp(time.time() - 7200).replace(microsecond=0)
        later = start + timedelta(minutes=30)
        _half_hours(p.data_dir, [(start.isoformat(), 40.0), (later.isoformat(), 45.0)])
        con = sqlite3.connect(os.path.join(p.data_dir, "energy_timeseries.db"))
        con.execute("UPDATE halfhourly SET battery_charge_kwh=1.75, battery_discharge_kwh=0.0 "
                    "WHERE slot_start=?", (later.isoformat(),))
        con.commit()
        con.close()
        first, second = p.get_dashboard_history(24)["slots"]
        self.assertIn("charge_kwh", first)
        self.assertIsNone(first["charge_kwh"])
        self.assertIsNone(first["discharge_kwh"])
        self.assertEqual(second["charge_kwh"], 1.75)
        self.assertEqual(second["discharge_kwh"], 0.0)


class TestThePluginsOwnPage(unittest.TestCase):
    """The words. tests/test_dashboard_sunrise_rows.py runs the script itself."""

    @classmethod
    def setUpClass(cls):
        path = os.path.join(os.path.dirname(os.path.abspath(plugin.__file__)), "dashboard.html")
        with open(path, encoding="utf-8") as fh:
            cls.page = fh.read()

    def test_the_two_rows_and_their_small_line_are_there(self):
        self.assertIn(">Lasts until sunrise</span>", self.page)
        self.assertIn(">Battery at sunrise</span>", self.page)
        self.assertIn('id="dec-dawn-when"', self.page)
        self.assertNotIn("Dawn viable", self.page)

    def test_each_case_has_its_words(self):
        for words in ("after the 2am charge", "even without tonight's charge",
                      "without tonight's charge it would be ", "not known yet"):
            self.assertIn(words, self.page)


if __name__ == "__main__":
    unittest.main()
