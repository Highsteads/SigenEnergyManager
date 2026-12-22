#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_cost_figures_2026_12_22.py
# Description: The money figures put right on 22-12-2026: a half hour that straddles a
#              price change, today's half hour still open, days with no price of their
#              own, a day Octopus never completes, free-hour credits and pennies.
#              All names and figures are made up.
# Author:      CliveS & Claude Sonnet 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import os
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

# Importing test_flux_supervisor installs the indigo stub the plugin needs.
from test_flux_supervisor import LONDON, _seed_flux_day, _mk_plugin, _evidence

import economics
import plugin

UTC = timezone.utc
DAY = "2026-09-18"


def _priced_plugin():
    """Flux prices for 17 and 18 September, both agreements begun before."""
    p = _mk_plugin()
    _seed_flux_day(p, datetime(2026, 9, 17, 17, 0, tzinfo=LONDON))
    ev = _evidence()
    ev["export_valid_from"] = "2026-09-16T23:00:00Z"
    ev["import_valid_from"] = "2026-09-16T23:00:00Z"
    p.store["flux_account_evidence"] = ev
    return p


def _price_at(p, side, hour, minute=0):
    at = datetime(2026, 9, 18, hour, minute, tzinfo=LONDON)
    for span in p._flux_rate_spans(f"flux_{side}_slots"):
        if span.start <= at < span.end:
            return float(span.p)
    raise AssertionError("no price")


def _halfhours(p, rows):
    """rows: (start 'HH:MM:SS', end, import kWh, export kWh, home kWh)."""
    con = sqlite3.connect(os.path.join(p.data_dir, "energy_timeseries.db"))
    con.execute("CREATE TABLE IF NOT EXISTS halfhourly (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "slot_start TEXT, slot_end TEXT, grid_import_kwh REAL, grid_export_kwh REAL, "
                "home_kwh REAL)")
    con.executemany("INSERT INTO halfhourly (slot_start, slot_end, grid_import_kwh, "
                    "grid_export_kwh, home_kwh) VALUES (?,?,?,?,?)",
                    [(f"{DAY}T{a}", f"{DAY}T{b}", i, e, h) for a, b, i, e, h in rows])
    con.commit()
    con.close()


def _epoch(hour, minute, second=0, day=18):
    return datetime(2026, 9, day, hour, minute, second, tzinfo=LONDON).timestamp()


def _readings(p, rows):
    """rows: (epoch, import counter, export counter, home counter)."""
    p._init_money_readings()
    con = sqlite3.connect(os.path.join(p.data_dir, "energy_timeseries.db"))
    con.executemany("INSERT OR REPLACE INTO money_readings VALUES (?,?,?,?)", rows)
    con.commit()
    con.close()


class TestPriceChangeInsideAHalfHour(unittest.TestCase):

    def test_the_counter_readings_beat_a_row_that_straddles_the_change(self):
        p = _priced_plugin()
        # The half-hour row began at 01:45, so half of the cheap charge looks dear.
        _halfhours(p, [("01:45:00", "02:15:00", 4.0, 0.0, 0.0)])
        _readings(p, [(_epoch(0, 0, 20), 100.0, 0.0, 0.0),
                      (_epoch(1, 30, 20), 100.0, 0.0, 0.0),
                      (_epoch(2, 0, 20), 100.0, 0.0, 0.0),
                      (_epoch(2, 30, 20), 104.0, 0.0, 0.0),
                      (_epoch(0, 0, 20, day=19), 104.0, 0.0, 0.0)])
        with patch.object(plugin, "log"):
            rate = p._import_rate_for_day_p(DAY)
        self.assertAlmostEqual(rate, _price_at(p, "import", 2, 15), places=2)

    def test_a_reading_taken_just_after_the_half_hour_takes_one_price(self):
        p = _priced_plugin()
        _readings(p, [(_epoch(0, 0, 20), 100.0, 0.0, 0.0),
                      (_epoch(4, 31, 40), 100.0, 0.0, 0.0),
                      (_epoch(5, 1, 40), 104.0, 0.0, 0.0),
                      (_epoch(0, 0, 20, day=19), 104.0, 0.0, 0.0)])
        _halfhours(p, [("04:30:00", "05:00:00", 4.0, 0.0, 0.0)])
        with patch.object(plugin, "log"):
            rate = p._import_rate_for_day_p(DAY)
        self.assertNotAlmostEqual(_price_at(p, "import", 4, 45), _price_at(p, "import", 5), places=1)
        self.assertAlmostEqual(rate, _price_at(p, "import", 4, 45), places=4)

    def test_without_readings_the_half_hour_record_still_answers(self):
        p = _priced_plugin()
        _halfhours(p, [("01:45:00", "02:15:00", 4.0, 0.0, 0.0)])
        with patch.object(plugin, "log"):
            rate = p._import_rate_for_day_p(DAY)
        mean = (_price_at(p, "import", 1, 45) + _price_at(p, "import", 2, 5)) / 2.0
        self.assertAlmostEqual(rate, mean, places=2)

    def test_a_counter_that_goes_backwards_falls_back(self):
        p = _priced_plugin()
        _halfhours(p, [("12:00:00", "12:30:00", 4.0, 0.0, 0.0)])
        _readings(p, [(_epoch(0, 0, 20), 100.0, 0.0, 0.0),
                      (_epoch(2, 30, 20), 50.0, 0.0, 0.0),
                      (_epoch(0, 0, 20, day=19), 60.0, 0.0, 0.0)])
        with patch.object(plugin, "log"):
            rate = p._import_rate_for_day_p(DAY)
        self.assertAlmostEqual(rate, _price_at(p, "import", 12), places=2)

    def test_a_reading_is_kept_once_for_each_half_hour(self):
        p = _priced_plugin()
        de = MagicMock()
        p.daily_energy = de

        def at(hour, minute, second=0, imp=1.0):
            when = _epoch(hour, minute, second)
            de.latest = {k: {"kwh": imp, "read_at": when}
                         for k in ("gridImport", "gridExport", "home")}
            p._note_money_reading()

        p._init_money_readings()
        at(1, 0, 5)
        at(1, 10)                 # same half hour: not kept
        at(1, 30, 40, imp=2.0)
        de.latest["home"]["read_at"] = _epoch(1, 40)
        de.latest["gridImport"]["read_at"] = _epoch(2, 1)
        p._note_money_reading()   # the house figure is from the old half hour
        con = sqlite3.connect(os.path.join(p.data_dir, "energy_timeseries.db"))
        n = con.execute("SELECT COUNT(*) FROM money_readings").fetchone()[0]
        con.close()
        self.assertEqual(n, 2)

    def _rate_with_readings(self, readings):
        """The day weighed with these readings, beside a half-hour row at noon."""
        p = _priced_plugin()
        _halfhours(p, [("12:00:00", "12:30:00", 4.0, 0.0, 0.0)])
        _readings(p, readings)
        with patch.object(plugin, "log"):
            return p, p._import_rate_for_day_p(DAY)

    def test_a_finished_day_with_no_closing_reading_falls_back(self):
        p, rate = self._rate_with_readings([(_epoch(0, 0, 20), 100.0, 0.0, 0.0),
                                            (_epoch(2, 0, 20), 100.0, 0.0, 0.0),
                                            (_epoch(2, 30, 20), 104.0, 0.0, 0.0)])
        self.assertNotAlmostEqual(_price_at(p, "import", 2, 15), _price_at(p, "import", 12),
                                  places=1)
        self.assertAlmostEqual(rate, _price_at(p, "import", 12), places=2)

    def test_a_first_reading_that_is_late_falls_back(self):
        p, rate = self._rate_with_readings([(_epoch(2, 0, 20), 100.0, 0.0, 0.0),
                                            (_epoch(2, 30, 20), 104.0, 0.0, 0.0),
                                            (_epoch(0, 0, 20, day=19), 104.0, 0.0, 0.0)])
        self.assertAlmostEqual(rate, _price_at(p, "import", 12), places=2)

    def test_a_restart_does_not_write_over_the_half_hours_first_reading(self):
        p = _priced_plugin()
        _readings(p, [(_epoch(1, 0, 5), 1.0, 1.0, 1.0)])
        p.daily_energy = MagicMock()
        p.daily_energy.latest = {k: {"kwh": 9.0, "read_at": _epoch(1, 10)}
                                 for k in ("gridImport", "gridExport", "home")}
        p.store.pop("money_reading_bucket", None)
        p._note_money_reading()
        con = sqlite3.connect(os.path.join(p.data_dir, "energy_timeseries.db"))
        kept = con.execute("SELECT grid_import FROM money_readings").fetchall()
        con.close()
        self.assertEqual(kept, [(1.0,)])


class TestTodaysOpenHalfHour(unittest.TestCase):

    def _plugin_for_today(self):
        p = _priced_plugin()
        _halfhours(p, [("12:00:00", "12:30:00", 0.0, 1.0, 0.0)])
        de = MagicMock()
        de.latest = {"gridExport": {"kwh": 13.0, "read_at": _epoch(16, 30)}}
        p.daily_energy = de
        p.store["hh_anchor_lifetime"] = {"gridExport": 11.0}
        p.store["hh_anchor_epoch"] = _epoch(16, 0)
        p.store["hh_anchor_at"] = f"{DAY}T16:00:00"
        return p

    def test_the_part_still_open_is_priced(self):
        p = self._plugin_for_today()
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_local_today_str", return_value=DAY):
            rate = p._export_rate_for_day_p(DAY)
        day, peak = _price_at(p, "export", 12), _price_at(p, "export", 16, 15)
        self.assertNotAlmostEqual(day, peak, places=1)
        self.assertAlmostEqual(rate, (day + 2.0 * peak) / 3.0, places=2)

    def test_a_past_day_has_no_open_part(self):
        p = self._plugin_for_today()
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_local_today_str", return_value="2026-09-19"):
            rate = p._export_rate_for_day_p(DAY)
        self.assertAlmostEqual(rate, _price_at(p, "export", 12), places=2)

    def test_a_marker_older_than_the_newest_row_is_not_counted_again(self):
        p = self._plugin_for_today()
        p.store["hh_anchor_at"] = f"{DAY}T12:00:00"    # the 12:30 row came after it
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_local_today_str", return_value=DAY):
            rate = p._export_rate_for_day_p(DAY)
        self.assertAlmostEqual(rate, _price_at(p, "export", 12), places=2)


def _meter(day_hours):
    """[(start_utc, end_utc, kWh)] for (hour, minute, kWh) London times on 18 Sep."""
    out = []
    for hour, minute, kwh in day_hours:
        a = datetime(2026, 9, 18, hour, minute, tzinfo=LONDON).astimezone(UTC)
        out.append((a, a + timedelta(minutes=30), kwh))
    return out


class TestSettledDaysFromOctopusReadings(unittest.TestCase):

    def _plugin(self):
        p = _priced_plugin()
        o = p.octopus = MagicMock()
        o.gas_mprn = o.gas_serial = ""
        o.get_account_financials.return_value = {"elec": {"standing_p": 50.0, "unit_p": 99.0}}
        spans = [(s.start, s.end, s.p) for s in p._flux_rate_spans("flux_import_slots")]
        o.get_import_prices_for_day.return_value = spans
        readings = _meter([(1, 30, 0.5), (2, 0, 8.0)])
        o.get_import_kwh_for_date.return_value = {
            "kwh": 8.5, "slots": 48, "complete": True, "readings": readings}
        p.export_mpan = p.export_serial = ""
        return p

    def _history(self, p, rows):
        with open(os.path.join(p.data_dir, "daily_history.json"), "w", encoding="utf-8") as fh:
            json.dump(rows, fh)

    def _read(self, p):
        with open(os.path.join(p.data_dir, "daily_history.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def _row(self, **more):
        row = {"date": DAY, "grid_import_kwh": 8.5, "grid_export_kwh": 3.0,
               "rate_today_p": 20.0, "import_rate_basis": "weighted",
               "export_rate_p": 11.0, "export_rate_basis": "weighted",
               "elec_standing_p_day": 50.0}
        row.update(more)
        return row

    def _expected(self, p):
        return (0.5 * _price_at(p, "import", 1, 30) + 8.0 * _price_at(p, "import", 2, 0)) / 8.5

    def test_a_day_settles_at_the_price_of_each_half_hour_bought(self):
        p = self._plugin()
        self._history(p, [self._row()])
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_london_now",
                   return_value=datetime(2026, 9, 21, 12, 0, tzinfo=LONDON)):
            p._settle_whole_house_costs()
        row = self._read(p)[0]
        self.assertTrue(row["cost_settled"])
        self.assertEqual(row["import_rate_basis"], "metered")
        self.assertAlmostEqual(row["rate_today_p"], self._expected(p), places=3)
        self.assertEqual(row["elec_unit_cost_gbp"], round(8.5 * self._expected(p) / 100.0, 2))
        # no export meter: the export side is left as it was
        self.assertEqual((row["export_rate_p"], row["export_rate_basis"]), (11.0, "weighted"))

    def test_export_is_priced_when_all_its_readings_are_in(self):
        p = self._plugin()
        p.export_mpan, p.export_serial = "X", "Y"
        p.octopus.get_export_kwh_for_date.return_value = {
            "kwh": 2.0, "slots": 48, "complete": True, "readings": _meter([(17, 0, 2.0)])}
        export = p._flux_rate_spans("flux_export_slots")
        p._past_day_export_spans = lambda d: export
        self._history(p, [self._row()])
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_london_now",
                   return_value=datetime(2026, 9, 21, 12, 0, tzinfo=LONDON)):
            p._settle_whole_house_costs()
        row = self._read(p)[0]
        self.assertEqual(row["export_rate_basis"], "metered")
        self.assertAlmostEqual(row["export_rate_p"], _price_at(p, "export", 17), places=3)
        # the money is still the inverter's kWh at that price
        self.assertEqual(row["export_revenue_gbp"],
                         round(3.0 * _price_at(p, "export", 17) / 100.0, 2))

    def test_no_prices_keeps_our_own_rate(self):
        p = self._plugin()
        p.octopus.get_import_prices_for_day.return_value = None
        self._history(p, [self._row()])
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_london_now",
                   return_value=datetime(2026, 9, 21, 12, 0, tzinfo=LONDON)):
            p._settle_whole_house_costs()
        row = self._read(p)[0]
        self.assertEqual((row["rate_today_p"], row["import_rate_basis"]), (20.0, "weighted"))

    def test_days_already_settled_are_priced_again_a_few_at_a_time(self):
        p = self._plugin()
        old = self._row(cost_settled=True, import_kwh_octo=8.5, elec_unit_cost_gbp=1.7,
                        elec_standing_gbp=0.5, gas_unit_cost_gbp=0.0, gas_standing_gbp=0.0,
                        whole_house_bill_gbp=2.2, export_revenue_gbp=0.33,
                        wh_net_gbp=-1.87, covered=False)
        self._history(p, [old])
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_local_today_str", return_value="2026-12-01"):
            self.assertEqual(p._price_settled_days_from_readings(), 1)
            self.assertEqual(p._price_settled_days_from_readings(), 0)
        row = self._read(p)[0]
        self.assertEqual(row["import_rate_basis"], "metered")
        self.assertEqual(row["elec_unit_cost_gbp"], round(8.5 * self._expected(p) / 100.0, 2))
        self.assertEqual(p.octopus.get_import_kwh_for_date.call_count, 1)

    def test_without_an_export_meter_a_priced_import_is_not_asked_for_again(self):
        p = self._plugin()
        self._history(p, [self._row(cost_settled=True, import_rate_basis="metered")])
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_local_today_str", return_value="2026-12-01"):
            self.assertEqual(p._price_settled_days_from_readings(), 0)
        p.octopus.get_import_kwh_for_date.assert_not_called()

    def test_a_settled_export_is_priced_though_the_import_already_is(self):
        p = self._plugin()
        p.export_mpan, p.export_serial = "X", "Y"
        p.octopus.get_export_kwh_for_date.return_value = {
            "kwh": 2.0, "slots": 48, "complete": True, "readings": _meter([(17, 0, 2.0)])}
        export = p._flux_rate_spans("flux_export_slots")
        p._past_day_export_spans = lambda d: export
        self._history(p, [self._row(cost_settled=True, import_rate_basis="metered")])
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_local_today_str", return_value="2026-12-01"):
            self.assertEqual(p._price_settled_days_from_readings(), 1)
        self.assertEqual(self._read(p)[0]["export_rate_basis"], "metered")

    def _before_the_agreement(self):
        p = self._plugin()
        p.store["flux_account_evidence"]["import_valid_from"] = "2026-09-20T23:00:00Z"
        return p

    def test_a_day_before_the_agreement_is_not_asked_about_again(self):
        p = self._before_the_agreement()
        self._history(p, [self._row(cost_settled=True)])
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_local_today_str", return_value="2026-12-01"):
            self.assertEqual(p._price_settled_days_from_readings(), 0)
        p.octopus.get_import_kwh_for_date.assert_not_called()

    def test_a_day_before_the_agreement_has_no_metered_price(self):
        readings = _meter([(2, 0, 8.0)])
        self.assertIsNotNone(self._plugin()._metered_rate_p("import", DAY, readings))
        self.assertIsNone(
            self._before_the_agreement()._metered_rate_p("import", DAY, readings))


def _ledger_with(credit_days):
    """Two credits paid on the 16th; no claims left."""
    return {"version": 3, "claims": {}, "settled_hours": {},
            "assigned_credit_keys": ["2026-09-16|293|WEEKEND_HAPPY_HOUR"],
            "credit_days": credit_days}


class TestFreeHourCredits(unittest.TestCase):

    def _plugin(self, ledger):
        p = _priced_plugin()
        with open(p._free_hour_ledger_path(), "w", encoding="utf-8") as fh:
            json.dump(ledger, fh)
        with open(os.path.join(p.data_dir, "daily_history.json"), "w", encoding="utf-8") as fh:
            json.dump([self._row("2026-09-13"), self._row("2026-09-16")], fh)
        return p

    def _row(self, date):
        return {"date": date, "cost_settled": True, "elec_unit_cost_gbp": 4.0,
                "elec_standing_gbp": 1.0, "gas_unit_cost_gbp": 0.0, "gas_standing_gbp": 0.0,
                "whole_house_bill_gbp": 5.0, "export_revenue_gbp": 1.0, "wh_net_gbp": -4.0,
                "covered": False, "home_kwh": 10.0, "grid_import_kwh": 16.0,
                "grid_export_kwh": 4.0, "rate_today_p": 25.0, "export_rate_p": 25.0}

    def _rows(self, p):
        with open(os.path.join(p.data_dir, "daily_history.json"), encoding="utf-8") as fh:
            return {r["date"]: r for r in json.load(fh)}

    def test_the_credit_lands_on_the_day_of_the_free_hour(self):
        p = self._plugin(_ledger_with({"2026-09-16|293|WEEKEND_HAPPY_HOUR": "2026-09-13"}))
        p._write_free_credits_to_history()
        rows = self._rows(p)
        card = economics.Economics._wh_card_from_row(rows["2026-09-13"])
        self.assertEqual((card["free_gbp"], card["net_gbp"], card["bill_gbp"]), (2.93, -1.07, 5.0))
        self.assertNotIn("free_gbp", economics.Economics._wh_card_from_row(rows["2026-09-16"]))

    def test_without_a_known_hour_it_lands_on_the_day_paid_and_moves_later(self):
        p = self._plugin(_ledger_with({}))
        p._write_free_credits_to_history()
        self.assertEqual(self._rows(p)["2026-09-16"]["free_credit_gbp"], 2.93)
        ledger = _ledger_with({"2026-09-16|293|WEEKEND_HAPPY_HOUR": "2026-09-13"})
        with open(p._free_hour_ledger_path(), "w", encoding="utf-8") as fh:
            json.dump(ledger, fh)
        self.assertEqual(p._write_free_credits_to_history(), 2)
        rows = self._rows(p)
        self.assertNotIn("free_credit_gbp", rows["2026-09-16"])
        self.assertEqual(rows["2026-09-13"]["free_credit_gbp"], 2.93)
        self.assertEqual(p._write_free_credits_to_history(), 0)

    def test_month_series_periods_and_yesterday_count_it(self):
        p = self._plugin(_ledger_with({"2026-09-16|293|WEEKEND_HAPPY_HOUR": "2026-09-13"}))
        p._write_free_credits_to_history()
        p.octopus = MagicMock()
        p.octopus.get_account_financials.return_value = None
        with patch.object(plugin, "_london_now",
                          return_value=datetime(2026, 9, 14, 12, 0, tzinfo=LONDON)):
            wh = p._whole_house_summary(25.0, 25.0)
            periods = p._period_economics_summary(25.0, 25.0)
            y, _ = p._yesterday_economics(25.0, 25.0)
        self.assertEqual(wh["month"]["free_gbp"], 2.93)
        self.assertEqual(wh["month"]["net_gbp"], round(2.0 - 10.0 + 2.93, 2))
        self.assertEqual([d.get("free") for d in wh["series30"]], [2.93, None])
        self.assertEqual(periods["month"]["free_total_gbp"], 2.93)
        self.assertEqual(periods["month"]["net_total_gbp"], round(2.0 - 8.0 + 2.93, 2))
        self.assertEqual(periods["month"]["benefit_total_gbp"], round(5.0 - 8.0 + 2.0 + 2.93, 2))
        self.assertEqual(y["free_gbp"], 2.93)
        self.assertEqual(y["net_today_gbp"], round(1.0 - 4.0 + 2.93, 2))

    def test_the_hours_day_is_kept_after_the_claim_goes_and_is_sent(self):
        import free_hour_credits as fh
        ledger = fh.new_ledger()
        claim = fh._claim(ledger, "2026-09-13")
        credit = {"id": "1", "posted": "2026-09-16", "amount_p": 293,
                  "reason": "WEEKEND_HAPPY_HOUR"}
        fh._attach(ledger, claim, credit, 293, None)
        self.assertEqual(ledger["credit_days"], {fh.credit_key(credit): "2026-09-13"})
        ledger.pop("credit_days")                    # a credit attached by an older version
        claim["closed_at"] = "2026-09-17T00:00:00+00:00"
        claim["hours"] = {"1": {"start": "2026-09-13T12:00:00+00:00",
                                "end": "2026-09-13T13:00:00+00:00", "rate_p": 20.0,
                                "meter_kwh": 1.0}}
        fh.prune(ledger, datetime(2026, 12, 13, tzinfo=UTC))
        self.assertEqual(ledger["claims"], {})
        self.assertEqual(ledger["credit_days"], {fh.credit_key(credit): "2026-09-13"})

        p = self._plugin(ledger)
        fh._claim(ledger, "2026-09-20")
        with open(p._free_hour_ledger_path(), "w", encoding="utf-8") as out:
            json.dump(ledger, out)
        reply = p.get_dashboard_halfhourly(30)
        self.assertEqual(reply["free_hour_credits"][0]["for"], "2026-09-13")
        self.assertEqual(reply["free_hour_waiting"], ["2026-09-20"])


class TestEveryDayCanBeAskedFor(unittest.TestCase):
    """F-086: the history files are never pruned, so no 800-day ceiling."""

    def test_two_thousand_days_reach_the_plugin(self):
        import web_dashboard
        for path, method in (("/api/daily", "get_dashboard_daily"),
                             ("/api/halfhourly", "get_dashboard_halfhourly")):
            handler = object.__new__(web_dashboard._DashboardHandler)
            handler.path = f"{path}?days=2000"
            handler._plugin_ref = MagicMock()
            handler._authorised = lambda: True
            handler._send_api = lambda call: call()
            handler.do_GET()
            getattr(handler._plugin_ref, method).assert_called_once_with(days=2000)


class TestADayIsPricedOnlyFromItsOwnRow(unittest.TestCase):
    """F-059, F-069."""

    def _econ(self):
        e = object.__new__(plugin.Plugin)
        e.data_dir = _priced_plugin().data_dir
        e.octopus = None
        e.logger = MagicMock()
        e.pluginPrefs = {}
        e.store = {}
        return e

    ROW = {"date": "2026-04-14", "grid_import_kwh": 10.0, "grid_export_kwh": 2.0,
           "home_kwh": 12.0, "export_rate_p": 15.0, "elec_standing_p_day": 50.0}

    def test_the_tables_do_not_borrow_todays_price(self):
        out = self._econ()._econ._aggregate_days([dict(self.ROW)], 15.0, 25.0, 50.0)
        self.assertIsNone(out["import_total_gbp"])
        self.assertIsNone(out["benefit_total_gbp"])
        self.assertTrue(out["incomplete"])
        self.assertEqual(out["export_total_gbp"], 0.3)

    def test_a_day_with_no_price_is_not_settled_at_the_ledgers(self):
        ledger = {"elec_unit_p": 25.0, "elec_standing_p": 50.0, "gas_unit_p": 7.0,
                  "gas_standing_p": 30.0, "export_p": 15.0}
        self.assertIsNone(economics.Economics._settled_cost_fields(
            dict(self.ROW), 10.0, 0.0, None, ledger))

    def test_the_midnight_row_takes_the_price_of_the_day_it_records(self):
        from test_review_2026_10_02 import _mk
        day = "2026-10-01"
        p = _mk()
        p.latest_rates_data = {"tracker": {"today_p": 16.0},
                               "tariff_info": {"tariff_key": "tracker"}}
        a = datetime(2026, 10, 1, tzinfo=LONDON)
        p.octopus = MagicMock()
        p.octopus.get_account_financials.return_value = None
        p.octopus.get_import_prices_for_day.return_value = [(a, a + timedelta(days=1), 21.0)]
        with patch.object(plugin, "log"):
            p._write_daily_history(day)
        with open(os.path.join(p.data_dir, "daily_history.json"), encoding="utf-8") as fh:
            row = json.load(fh)[-1]
        self.assertEqual((row["date"], row["rate_today_p"], row["import_rate_basis"]),
                         (day, 21.0, "flat"))

    def test_the_price_read_before_the_lock_is_the_one_used(self):
        from test_review_2026_10_02 import _mk
        day = "2026-10-01"
        p = _mk()
        p.latest_rates_data = {"tariff_info": {"tariff_key": "tracker"}}
        a = datetime(2026, 10, 1, tzinfo=LONDON)
        p.octopus = MagicMock()
        p.octopus.get_import_prices_for_day.return_value = [(a, a + timedelta(days=1), 30.0)]
        with patch.object(plugin, "log"):
            p._write_daily_history(day, prefetched={
                "financials": None, "import_prices": [(a, a + timedelta(days=1), 21.0)]})
        with open(os.path.join(p.data_dir, "daily_history.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)[-1]["rate_today_p"], 21.0)

    def test_off_flux_the_next_rates_refresh_fills_a_price_not_had_at_midnight(self):
        from test_review_2026_10_02 import _mk
        day = "2026-10-01"
        p = _mk()
        p.latest_rates_data = {"tariff_info": {"tariff_key": "tracker"}}
        a = datetime(2026, 10, 1, tzinfo=LONDON)
        p.octopus = MagicMock()
        p.octopus.get_current_tariff.return_value = {"tariff_key": "tracker",
                                                     "detected_key": "tracker"}
        p.octopus.get_all_monitored_rates.return_value = {"tracker": {"today_p": 16.0}}
        p.octopus.get_agile_rates.return_value = []
        p.octopus.get_account_financials.return_value = None
        p.octopus.get_import_prices_for_day.return_value = None     # midnight: no answer
        path = os.path.join(p.data_dir, "daily_history.json")

        def row():
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)[-1]

        with patch.object(plugin, "log"), \
             patch.object(p, "_update_tariff_device"), \
             patch.object(p, "_write_tariff_schedule_variables"):
            p._write_daily_history(day)
            self.assertIsNone(row()["rate_today_p"])
            p.octopus.get_import_prices_for_day.return_value = [
                (a, a + timedelta(days=1), 21.0)]
            p._refresh_octopus_rates()
        self.assertEqual((row()["rate_today_p"], row()["import_rate_basis"]),
                         (21.0, "agreement"))


class TestADayOctopusNeverCompletes(unittest.TestCase):
    """F-067."""

    DATE = "2026-09-10"

    def _run(self, age_days, own_record=True, runs=1, own_end="21:00:00", gone=4,
             complete=True):
        p = _priced_plugin()
        p.store["flux_account_evidence"] = {}
        start = datetime(2026, 9, 10, tzinfo=LONDON)
        halves = [start.astimezone(UTC) + timedelta(minutes=30 * i) for i in range(48)]
        missing = halves[38:38 + gone]
        readings = [(a, a + timedelta(minutes=30), 0.25) for a in halves if a not in missing]
        o = p.octopus = MagicMock()
        o.gas_mprn = o.gas_serial = ""
        o.get_account_financials.return_value = {"elec": {"standing_p": 50.0}}
        o.get_import_kwh_for_date.return_value = {
            "kwh": 0.25 * len(readings), "slots": len(readings), "complete": complete,
            "readings": readings}
        con = sqlite3.connect(os.path.join(p.data_dir, "energy_timeseries.db"))
        con.execute("CREATE TABLE halfhourly (slot_start TEXT, slot_end TEXT, "
                    "grid_import_kwh REAL, grid_export_kwh REAL)")
        if own_record:
            con.execute("INSERT INTO halfhourly VALUES (?, ?, 2.0, 0.0)",
                        (f"{self.DATE}T19:00:00", f"{self.DATE}T{own_end}"))
        con.commit()
        con.close()
        with open(os.path.join(p.data_dir, "daily_history.json"), "w", encoding="utf-8") as fh:
            json.dump([{"date": self.DATE, "rate_today_p": 20.0, "export_rate_p": 15.0,
                        "grid_export_kwh": 0.0, "elec_standing_p_day": 50.0}], fh)
        logger = MagicMock()
        p.logger = logger
        with patch.object(plugin, "log"), \
             patch.object(plugin, "_london_now",
                          return_value=start + timedelta(days=age_days, hours=12)):
            for _ in range(runs):
                p._econ._old_day_asked = {}
                p._settle_whole_house_costs()
        with open(os.path.join(p.data_dir, "daily_history.json"), encoding="utf-8") as fh:
            row = json.load(fh)[0]
        return row, [str(c.args[0]) for c in logger.info.call_args_list]

    def test_after_a_week_our_own_record_fills_the_gap(self):
        row, said = self._run(10)
        self.assertTrue(row["cost_settled"])
        self.assertEqual(row["cost_filled_halfhours"], 4)
        self.assertEqual(row["import_kwh_octo"], 13.0)
        self.assertTrue(any("never sent 4 of its 48 half hours, so they are taken" in s
                            for s in said), said)

    def test_a_single_missing_half_hour_is_one(self):
        row, said = self._run(10, gone=1, own_end="19:30:00", complete=False)
        self.assertEqual(row["cost_filled_halfhours"], 1)
        self.assertTrue(any("never sent 1 of its 48 half hours, so it is taken" in s
                            for s in said), said)

    def test_a_day_older_than_the_window_is_still_looked_at(self):
        row, _said = self._run(58)
        self.assertTrue(row["cost_settled"])

    def test_without_a_record_of_our_own_it_waits_and_says_so_once(self):
        row, said = self._run(10, own_record=False, runs=2)
        self.assertNotIn("cost_settled", row)
        why = [s for s in said if "44 of its 48" in s]
        self.assertEqual(len(why), 1, said)

    def test_a_recent_day_waits(self):
        row, _said = self._run(2)
        self.assertNotIn("cost_settled", row)

    def test_a_record_that_covers_only_part_of_the_gap_waits(self):
        row, _said = self._run(10, own_end="20:45:00")
        self.assertNotIn("cost_settled", row)


class TestGasIsMarkedAsAbout(unittest.TestCase):
    """F-068: a meter that reads in m3 is converted by a fixed factor."""

    def _cards(self, unit, burned=True):
        p = _priced_plugin()
        p.octopus = MagicMock()
        p.octopus.gas_mprn = p.octopus.gas_serial = "X"
        p.octopus.gas_unit = unit
        p.octopus.get_account_financials.return_value = {
            "elec": {"standing_p": 50.0, "unit_p": 20.0},
            "gas": {"standing_p": 30.0, "unit_p": 7.0}}
        with open(os.path.join(p.data_dir, "daily_history.json"), "w", encoding="utf-8") as fh:
            # an older settled day with a gas figure, which later days borrow
            gas = [{"date": "2026-09-12", "cost_settled": True, "gas_kwh": 5.0}] if burned else []
            json.dump(gas + [{"date": "2026-09-13", "rate_today_p": 20.0, "grid_import_kwh": 1.0,
                              "grid_export_kwh": 0.0}], fh)
        with patch.object(plugin, "_london_now",
                          return_value=datetime(2026, 9, 14, 12, 0, tzinfo=LONDON)):
            out = p._econ._whole_house_summary(20.0, 15.0, 1.0, 0.0)
        return [out["yesterday"], out["today"]]

    def test_an_m3_meter_carries_the_flag(self):
        self.assertEqual([c.get("gas_estimated_factor") for c in self._cards("m3")], [True, True])

    def test_a_kwh_meter_does_not(self):
        self.assertEqual([c.get("gas_estimated_factor") for c in self._cards("kwh")], [None, None])

    def test_a_standing_charge_alone_estimates_nothing(self):
        cards = self._cards("m3", burned=False)
        self.assertEqual([c["gas_gbp"] for c in cards], [0.3, 0.3])
        self.assertEqual([c.get("gas_estimated_factor") for c in cards], [None, None])


class TestPennies(unittest.TestCase):
    """F-071: each part to pennies first, and every total a sum of those."""

    # 1.004 + 0.604 + 2.004 + 0.29 is 3.902, but the four figures on show make 3.89.
    PARTS = (1.004, 0.604, 2.004, 0.29)

    def test_a_card_adds_up(self):
        a, b, c, d = self.PARTS
        card = economics.Economics._wh_build_card(10.0, 20.0, a * 10, 19.45,
                                                  b * 100, 10.0, c * 10, d * 100,
                                                  provisional=True, gas_estimated=False)
        self.assertEqual((card["electric_gbp"], card["gas_gbp"], card["bill_gbp"]),
                         (1.60, 2.29, 3.89))
        self.assertEqual((card["export_gbp"], card["net_gbp"], card["covered"]),
                         (3.89, 0.0, True))
        self.assertEqual(str(card["net_gbp"]), "0.0")

    def test_a_saved_row_is_added_up_again(self):
        card = economics.Economics._wh_card_from_row(
            {"cost_settled": True, "elec_unit_cost_gbp": 1.0, "elec_standing_gbp": 0.6,
             "gas_unit_cost_gbp": 2.0, "gas_standing_gbp": 0.29,
             "whole_house_bill_gbp": 3.90, "export_revenue_gbp": 1.0, "wh_net_gbp": -2.90,
             "covered": False})
        self.assertEqual((card["bill_gbp"], card["net_gbp"]), (3.89, -2.89))

    def test_settling_saves_totals_that_are_the_sum_of_the_parts(self):
        a, b, c, d = self.PARTS
        ledger = {"elec_standing_p": b * 100, "gas_unit_p": c * 10, "gas_standing_p": d * 100,
                  "export_p": 15.0}
        got = economics.Economics._settled_cost_fields(
            {"date": "2026-09-13", "rate_today_p": a * 10, "grid_export_kwh": 0.0},
            10.0, 10.0, None, ledger)
        self.assertEqual((got["whole_house_bill_gbp"], got["wh_net_gbp"]), (3.89, -3.89))
        rec = dict(got, rate_today_p=a * 10, export_rate_p=15.0, grid_export_kwh=0.0,
                   whole_house_bill_gbp=9.0)
        plugin.Plugin._resettle_day_money(rec)
        self.assertEqual((rec["whole_house_bill_gbp"], rec["wh_net_gbp"]), (3.89, -3.89))

    def test_todays_net_and_benefit_are_made_of_the_figures_shown(self):
        got = economics.Economics._compute_daily_economics(
            1.0, 1.0, 1.0, 1.004 * 100, 2.008 * 100, grid_only_rate_p=3.004 * 100)
        self.assertEqual((got["net_today_gbp"], got["solar_benefit_gbp"]), (1.01, 4.01))
        got = economics.Economics._compute_daily_economics(
            1.0, 1.0, 1.0, 100.4, 100.6, grid_only_rate_p=100.4)
        # 1.01 - 1.00, not 1.006 - 1.004 rounded
        self.assertEqual(got["net_today_gbp"], 0.01)

    def test_a_tables_net_is_export_less_import_as_shown(self):
        econ = object.__new__(plugin.Plugin)
        econ.data_dir, econ.octopus, econ.logger, econ.pluginPrefs = (
            _priced_plugin().data_dir, None, MagicMock(), {})
        econ.store = {}
        out = econ._econ._aggregate_days(
            [{"date": "2026-09-13", "rate_today_p": 100.4, "export_rate_p": 100.6,
              "grid_import_kwh": 1.0, "grid_export_kwh": 1.0, "home_kwh": 1.0}], 15.0, None, 0.0)
        self.assertEqual(out["net_total_gbp"],
                         round(out["export_total_gbp"] - out["import_total_gbp"], 2))
        self.assertEqual(out["net_total_gbp"], 0.01)
