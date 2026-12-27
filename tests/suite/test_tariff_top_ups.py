#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_tariff_top_ups.py
# Description: Three charging faults on tariffs other than Flux (5.157.1). On Go and the two
#              Intelligent ones a full battery began a charge of a minute or so all night. On
#              Agile a top-up could begin minutes before the price went up. And a charge that
#              the battery had stopped taking ran on for ever, through Agile's 4pm peak.
#              Prices and sun are made up, as in test_agile_morning.py.
# Author:      CliveS & Claude Opus 5.6
# Date:        27-12-2026
# Version:     1.0

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_dull_day_dawn as DD                # noqa: E402
import test_review_2026_11_01 as RV            # noqa: E402
import battery_manager as bm                   # noqa: E402
import plugin                                  # noqa: E402
from test_agile_morning import _decide, _slots, _snap      # noqa: E402

WINDOWS = {bm.TARIFF_GO: ("00:30", "05:30"), bm.TARIFF_IGO: ("23:30", "05:30"),
           bm.TARIFF_IFLUX: ("19:00", "16:00")}
HUNGRY  = dict(weekday_kwh=36.0, monday_kwh=36.0)


def _window(key, when, soc, **extra):
    start, end = WINDOWS.get(key, ("02:00", "05:00"))
    tariff = bm.TariffData(tariff_key=key, today_rate_p=30.0, cheap_start=start, cheap_end=end)
    return _decide(when, soc, tariff=tariff, **{**HUNGRY, **extra})


class TestAFullBatteryInACheapWindow(unittest.TestCase):

    def test_a_little_room_is_left_and_two_units_are_bought(self):
        for key in WINDOWS:
            for soc in (97.9, 95.0, 92.4):
                got = _window(key, "03:00", soc)
                self.assertEqual(got.action, bm.ACTION_SELF_CONSUMPTION, (key, soc, got.reason))
                self.assertIn("topped up when it has room for 2 kWh", got.reason)
            got = _window(key, "03:00", 92.2)
            self.assertEqual(got.action, bm.ACTION_START_IMPORT, key)
            self.assertEqual(got.target_soc_pct, 98.0)

    def test_the_last_half_hour_fills_it(self):
        for key, when in ((bm.TARIFF_GO, "05:05"), (bm.TARIFF_IGO, "05:05"),
                          (bm.TARIFF_IFLUX, "15:35")):
            self.assertEqual(_window(key, when, 96.0).action, bm.ACTION_START_IMPORT, key)
            self.assertEqual(_window(key, when, 97.5).action, bm.ACTION_SELF_CONSUMPTION, key)

    def test_a_night_has_a_few_charges_not_dozens(self):
        for key in (bm.TARIFF_GO, bm.TARIFF_IGO):
            begun, target, kwh = 0, None, 21.0
            for minute in range(35, 330):
                when = f"2026-12-21 {minute // 60:02d}:{minute % 60:02d}"
                got  = _window(key, when, kwh / 0.35, import_pending=target is not None)
                if target is None and got.action == bm.ACTION_START_IMPORT:
                    begun, target = begun + 1, got.target_soc_pct * 0.35
                if target is None:
                    kwh -= 1.0 / 60
                else:
                    kwh += 9.4 / 60
                    target = None if kwh >= target else target
            self.assertIn(begun, (1, 2, 3), key)
            self.assertGreater(kwh, 33.5, key)

    def test_a_charge_that_is_not_to_full_is_as_before(self):
        got = _window(bm.TARIFF_GO, "03:00", 60.0, today=DD.BRIGHT,
                      corrected_today_kwh=8.0, weekday_kwh=20.0, monday_kwh=20.0)
        self.assertEqual(got.action, bm.ACTION_START_IMPORT, got.reason)
        self.assertLess(got.target_soc_pct, 98.0)

    def test_flux_is_not_touched(self):
        """Its own window, by the rule itself: evaluate() never gets this far on Flux."""
        m      = bm.BatteryManager()
        tariff = bm.TariffData(tariff_key=bm.TARIFF_FLUX, cheap_start="02:00", cheap_end="05:00")
        snap = _snap("03:00", 97.9, tariff=tariff, **HUNGRY)
        got  = m._plan_tou_import(snap, m._calculate_24h_balance(snap), 98.0)
        self.assertEqual(got.action, bm.ACTION_START_IMPORT)


class TestAnAgileTopUpFinishesAtThePriceItBegan(unittest.TestCase):

    SLOTS = dict(at5=15.0, at6=22.0, at7=30.0)

    def _at(self, when, soc, **extra):
        return _decide(when, soc, slots=_slots(**{**self.SLOTS, "at3": 23.0, "at4": 23.0}),
                       **{**HUNGRY, **extra})

    def test_it_waits_when_the_price_rises_first(self):
        """2.1 kWh takes about 13 minutes."""
        got = self._at("05:55", 92.0)
        self.assertEqual(got.action, bm.ACTION_SELF_CONSUMPTION)
        self.assertIn("the price goes up at 06:00", got.reason)

    def test_with_time_to_finish_it_begins(self):
        self.assertEqual(self._at("05:32", 92.0).action, bm.ACTION_START_IMPORT)

    def test_a_real_charge_is_never_held(self):
        self.assertEqual(self._at("05:55", 60.0).action, bm.ACTION_START_IMPORT)

    def test_the_next_half_hour_at_the_same_price_or_unpriced_holds_nothing(self):
        flat = _slots(at3=23.0, at4=23.0, at5=15.0, at6=15.0, at7=30.0)
        self.assertEqual(_decide("05:55", 92.0, slots=flat, **HUNGRY).action,
                         bm.ACTION_START_IMPORT)
        rises = bm.BatteryManager._top_up_runs_into_dearer
        at, half = flat[0][0], timedelta(minutes=30)
        now = at + timedelta(minutes=25)
        self.assertFalse(rises({at: 15.0}, at, now, 2.1, 10.0))
        self.assertFalse(rises({at: 15.0, at + half: 14.0}, at, now, 2.1, 10.0))
        self.assertTrue(rises({at: 15.0, at + half: 16.0}, at, now, 2.1, 10.0))

    def test_the_last_minutes_before_the_peak_are_used(self):
        at  = datetime(2026, 12, 21, 15, 30, tzinfo=timezone.utc)
        got = bm.BatteryManager._top_up_runs_into_dearer(
            {at: 20.0, at + timedelta(minutes=30): 54.0}, at, at + timedelta(minutes=20), 4.0, 10.0)
        self.assertFalse(got)

    def test_nor_one_the_reserve_needs(self):
        got = self._at("05:55", 92.0, dawn_target_pct=99.0, today=DD.BRIGHT,
                       corrected_today_kwh=40.0, weekday_kwh=8.0, monday_kwh=8.0)
        self.assertEqual((got.action, got.import_purpose), (bm.ACTION_START_IMPORT, "reserve"))


class TestWhereItStoppedIsFull(unittest.TestCase):

    def test_a_charge_goes_no_higher_and_a_little_room_is_left(self):
        cheap = _slots(at1=15.0, at2=15.0, at3=15.0, at4=15.0, at5=15.0)
        for soc, action in ((95.9, bm.ACTION_SELF_CONSUMPTION), (91.0, bm.ACTION_SELF_CONSUMPTION),
                            (90.0, bm.ACTION_START_IMPORT)):
            for got in (_decide("03:00", soc, slots=cheap, charge_stalled_pct=96.0, **HUNGRY),
                        _window(bm.TARIFF_GO, "03:00", soc, charge_stalled_pct=96.0)):
                self.assertEqual(got.action, action, (soc, got.reason))
                if action == bm.ACTION_START_IMPORT:
                    self.assertEqual(got.target_soc_pct, 96.0)

    def test_a_reserve_above_it_does_not_ask_for_ever(self):
        bright = dict(today=DD.BRIGHT, corrected_today_kwh=40.0, dawn_target_pct=97.0,
                      charge_stalled_pct=94.0, weekday_kwh=8.0, monday_kwh=8.0)
        for key in (bm.TARIFF_GO, bm.TARIFF_TRACKER, bm.TARIFF_AGILE):
            tariff = bm.TariffData(tariff_key=key, today_rate_p=20.0, cheap_start="00:30",
                                   cheap_end="05:30", agile_slots=_slots())
            got = _decide("03:00", 93.8, tariff=tariff, **bright)
            self.assertEqual(got.action, bm.ACTION_SELF_CONSUMPTION, (key, got.reason))


    def test_an_axle_event_does_not_ask_for_ever(self):
        cover = dict(event_cover_active=True, event_cover_target_pct=97.0,
                     event_cover_reason="an event at 5pm", today=DD.BRIGHT)
        for stalled, soc, target in ((None, 93.0, 97.0), (94.0, 93.0, None), (94.0, 85.0, 94.0),
                                     (98.0, 96.0, 97.0)):
            snap = _snap("03:00", soc, charge_stalled_pct=stalled, **cover)
            got  = bm.BatteryManager._check_event_cover(snap, bm.SufficiencyBalance())
            self.assertEqual(got and got.target_soc_pct, target, (stalled, soc))


class TestAChargeThatStopsRising(unittest.TestCase):

    def setUp(self):
        self.p = p = RV._mk()
        p.modbus = RV._modbus()
        p._restore_import_cutoff = MagicMock()
        p._build_tariff_data = lambda: SimpleNamespace(tariff_key=self.key)
        self.key = bm.TARIFF_AGILE
        self.now = 1_800_000_000.0
        p.store.update({"import_active": True, "import_target_soc": 98.0, "import_until": None,
                        "export_active": False, "happy_hour_import_active": False,
                        "cheap_window_import_active": False})

    def _run(self, minutes, level):
        """A manager tick a minute, as the plugin makes them. The minute it stopped, or None."""
        with patch.object(plugin, "log") as self.log, \
                patch.object(plugin.time, "time", side_effect=lambda: self.now):
            for k in range(minutes):
                self.now += 60
                self.p.latest_inverter_data = {"batterySoc": level(k)}
                self.p._act_on_decision(bm.Decision(action=bm.ACTION_START_IMPORT,
                                                    target_soc_pct=98.0))
                if not self.p.store["import_active"]:
                    return k
        return None

    def test_it_is_stopped_after_half_an_hour(self):
        self.assertEqual(self._run(60, lambda k: 96.0), 30)
        self.p.modbus.set_self_consumption.assert_called_once()
        self.p._restore_import_cutoff.assert_called_once()
        self.assertIn("stayed at about 96.0% for half an hour", self.log.call_args.args[0])

    def test_a_slow_one_is_left_alone(self):
        self.assertIsNone(self._run(200, lambda k: round(50.0 + (k // 25) * 0.1, 1)))

    def test_near_full_a_trickle_is_a_stop(self):
        """0.1% in ten minutes is about 210 W: it held the house on the grid for hours."""
        self.assertIsNotNone(self._run(60, lambda k: round(95.0 + (k // 10) * 0.1, 1)))
        self.assertGreater(self._full_at(92.0), 95.0)

    def test_a_falling_level_is_not_full(self):
        self.assertIsNotNone(self._run(60, lambda k: 97.0 - k * 0.1))
        self.assertIsNone(self._full_at(94.0))
        self.assertEqual(self.log.call_args.kwargs["level"], "WARNING")

    def test_an_agile_charge_ends_at_the_next_4pm(self):
        for day, hour, want in ((21, 2, 21), (21, 11, 21), (21, 16, 22), (21, 23, 22)):
            got = self.p._import_window_end_utc(datetime(2026, 12, day, hour, tzinfo=timezone.utc))
            self.assertEqual(got, datetime(2026, 12, want, 16, tzinfo=timezone.utc), hour)

    def test_flux_and_an_unknown_tariff_are_left_alone(self):
        for self.key in (bm.TARIFF_FLUX, "unknown"):
            self.assertIsNone(self._run(60, lambda k: 96.0), self.key)

    def test_a_gap_in_the_readings_starts_the_clock_again(self):
        self.assertIsNone(self._run(20, lambda k: 96.0))
        self.now += 1200
        self.assertIsNone(self._run(20, lambda k: 96.0))

    def test_the_free_hour_keeps_its_own_end(self):
        self.p.store["happy_hour_import_active"] = True
        self.assertIsNone(self._run(60, lambda k: 96.0))

    def _full_at(self, soc, after=0.0):
        self.p.latest_inverter_data = {"batterySoc": soc}
        with patch.object(plugin.time, "time", return_value=self.now + after):
            return self.p._charge_stalled_pct()

    def test_a_high_level_is_taken_as_full_for_a_day(self):
        self._run(60, lambda k: 96.0)
        self.assertEqual(self._full_at(92.0), 96.0)
        self.assertIsNone(self._full_at(92.0, after=86401.0))

    def test_until_it_goes_higher_or_the_house_is_on_flux(self):
        self._run(60, lambda k: 96.0)
        self.assertIsNone(self._full_at(97.0))
        self.p.store.update({"import_active": True, "import_target_soc": 98.0})
        self._run(60, lambda k: 96.0)
        self.key = bm.TARIFF_FLUX
        self.assertIsNone(self._full_at(92.0))

    def test_a_low_level_is_a_fault_and_not_full(self):
        self._run(60, lambda k: 40.0)
        self.assertEqual(self.log.call_args.kwargs["level"], "WARNING")
        self.assertIsNone(self._full_at(40.0))
        self.p.store.update({"import_active": True, "import_target_soc": 98.0})
        self._run(60, lambda k: 40.0)
        self.assertEqual(self.log.call_args.kwargs["level"], "INFO")     # once a day in yellow

    def test_a_new_charge_has_a_clock_of_its_own(self):
        self.p.store["import_rise"] = (99.0, 0.0, self.now)
        self.p.modbus.force_charge.return_value = True
        self.assertTrue(self.p._force_charge(10000, 100.0))
        self.assertIsNone(self.p.store["import_rise"])


if __name__ == "__main__":
    unittest.main()
