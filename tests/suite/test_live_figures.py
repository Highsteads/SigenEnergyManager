#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_live_figures.py
# Description: The live solar and house watts in weak light, the day's solar peak,
#              the start of each half-hour record and the sentence that says when
#              the battery fills. All fixtures are made up.
# Author:      CliveS & Claude Sonnet 5.6
# Date:        22-12-2026
# Version:     1.0

import copy
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _tmpdirs                              # noqa: E402
import test_dashboard_figures as DF          # noqa: E402  (stubs indigo, imports plugin)
import _plugin_source                        # noqa: E402
import sigenergy_modbus                      # noqa: E402
import plugin                                # noqa: E402
import plugin_accounting                     # noqa: E402,F401


def _strings(*watts):
    return [{"v": 100.0, "a": 1.0, "w": w} for w in watts]


class TestShownSolar(unittest.TestCase):

    def test_the_arrays_fill_in_when_the_plant_figure_reads_low(self):
        shown = sigenergy_modbus.shown_solar_w
        self.assertEqual(shown(0, _strings(100, 57)), 118)
        self.assertEqual(shown(100, _strings(400)), 300)

    def test_an_old_array_reading_lifts_the_figure_by_300_w_at_most(self):
        shown = sigenergy_modbus.shown_solar_w
        self.assertEqual(shown(823, _strings(6291)), 1123)
        self.assertEqual(shown(0, _strings(4000)), 300)

    def test_the_plant_figure_stands_when_it_is_the_larger(self):
        self.assertEqual(sigenergy_modbus.shown_solar_w(3226, _strings(3531)), 3226)

    def test_without_every_array_the_plant_figure_stands(self):
        shown = sigenergy_modbus.shown_solar_w
        for strings in ([], None, [{"w": 400}, {"w": None}], [{"w": 400}, {}]):
            self.assertEqual(shown(5, strings), 5, strings)

    def test_no_plant_figure_is_not_nought(self):
        self.assertIsNone(sigenergy_modbus.shown_solar_w(None, _strings(400)))


class TestStatusInWeakLight(unittest.TestCase):

    def _ask(self, **inv):
        p = DF._status_plugin()
        p.latest_inverter_data = dict(inv, batterySoc=75.0)
        before = copy.deepcopy(p.latest_inverter_data)
        out = DF._status(p)
        self.assertEqual(p.latest_inverter_data, before)     # for show only
        return out

    def test_solar_and_house_both_take_the_arrays(self):
        out = self._ask(pvPowerWatts=0, gridPowerWatts=100, batteryPowerWatts=-833,
                        homePowerWatts=933, pvStrings=_strings(157))
        self.assertEqual(out["solar"]["power_w"], 118)
        self.assertEqual(out["home"]["load_w"], 1051)
        self.assertIs(out["solar"]["from_arrays"], True)

    def test_bright_sun_is_left_alone(self):
        out = self._ask(pvPowerWatts=893, gridPowerWatts=0, batteryPowerWatts=244,
                        homePowerWatts=649, pvStrings=_strings(900))
        self.assertEqual((out["solar"]["power_w"], out["home"]["load_w"]), (893, 649))
        self.assertIs(out["solar"]["from_arrays"], False)

    def test_the_house_figure_is_kept_when_it_cannot_be_worked_out(self):
        out = self._ask(pvPowerWatts=0, batteryPowerWatts=-833, homePowerWatts=933,
                        pvStrings=_strings(157))
        self.assertEqual(out["solar"]["power_w"], 118)
        self.assertEqual(out["home"]["load_w"], 933)

    def test_the_house_figure_never_goes_below_nought(self):
        out = self._ask(pvPowerWatts=0, gridPowerWatts=0, batteryPowerWatts=500,
                        homePowerWatts=40, pvStrings=_strings(157))
        self.assertEqual(out["home"]["load_w"], 0)

    def test_the_plants_house_figure_stands_when_the_arrays_are_not_used(self):
        out = self._ask(pvPowerWatts=893, gridPowerWatts=0, batteryPowerWatts=244,
                        homePowerWatts=700, pvStrings=_strings(900))
        self.assertEqual(out["home"]["load_w"], 700)

    def test_nothing_read_is_still_nothing(self):
        out = self._ask(pvStrings=_strings(157))
        self.assertIsNone(out["solar"]["power_w"])
        self.assertIsNone(out["home"]["load_w"])
        self.assertIs(out["solar"]["from_arrays"], False)


class TestTheDaysSolarPeak(unittest.TestCase):

    def _plugin(self, poll_s=None):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"peak_soc": 0.0, "min_soc": 100.0, "peak_pv_w": 0, "peak_pv_time": ""}
        if poll_s is not None:
            p.modbus_poll_s = poll_s
        return p

    def _feed(self, p, readings, apart_s=10.0, strings=None):
        clock = getattr(self, "_clock", 1000.0)
        for watts in readings:
            clock += apart_s
            data = {"batterySoc": 50.0, "pvStrings": strings}
            if watts is not None:
                data["pvPowerWatts"] = watts
            with patch.object(plugin.time, "monotonic", return_value=clock):
                p._track_energy_extremes(data)
        self._clock = clock
        return p.store["peak_pv_w"]

    def test_one_stray_reading_is_not_the_peak(self):
        p = self._plugin()
        self.assertEqual(self._feed(p, [585, 2201, 407]), 585)
        self.assertNotEqual(p.store["peak_pv_time"], "")

    def test_two_in_a_row_are(self):
        self.assertEqual(self._feed(self._plugin(), [900, 900]), 900)

    def test_one_reading_after_a_start_sets_nothing(self):
        p = self._plugin()
        self.assertEqual(self._feed(p, [900]), 0)
        self.assertEqual(p.store["peak_pv_time"], "")

    def test_readings_far_apart_do_not_pair(self):
        self.assertEqual(self._feed(self._plugin(), [900, 900], apart_s=300.0), 0)

    def test_a_slow_poll_setting_can_still_have_a_peak(self):
        self.assertEqual(self._feed(self._plugin(poll_s=120), [900, 900], apart_s=125.0), 900)

    def test_a_missed_reading_breaks_the_pair(self):
        self.assertEqual(self._feed(self._plugin(), [900, None, 900]), 0)

    def test_the_peak_is_the_figure_now_shows(self):
        self.assertEqual(self._feed(self._plugin(), [0, 0], strings=_strings(400)), 300)

    def test_one_cached_array_reading_cannot_set_the_peak_far_above_the_plant(self):
        # The cache hands the same array reading to poll after poll.
        self.assertEqual(self._feed(self._plugin(), [0] * 9, strings=_strings(4000)), 300)

    def test_readings_under_a_minute_apart_pair_however_short_the_poll(self):
        self.assertEqual(self._feed(self._plugin(poll_s=5), [900, 900], apart_s=45.0), 900)

    def test_an_equal_reading_later_does_not_move_the_time_of_the_peak(self):
        p = self._plugin()
        for hour in (11, 14):
            at = plugin.datetime(2026, 12, 10, hour, 0)
            with patch.object(plugin, "_london_wall_clock", return_value=at):
                self._feed(p, [900, 900])
        self.assertEqual(p.store["peak_pv_time"], "11:00")

    def test_a_saved_peak_is_not_lowered(self):
        p = self._plugin()
        p.store["peak_pv_w"] = 3000
        self.assertEqual(self._feed(p, [900, 900]), 3000)

    def test_midnight_forgets_the_reading_before_it(self):
        p = self._plugin()
        self._feed(p, [900])
        p._forget_last_solar_reading()
        self.assertEqual(self._feed(p, [900]), 0)
        self.assertIn("self._forget_last_solar_reading()",
                      _plugin_source.method_source("_check_midnight_impl"))


class TestHistorySaysWhenEachRecordStarted(unittest.TestCase):

    def test_each_record_carries_its_start(self):
        folder = _tmpdirs.mkdtemp()
        DF._half_hours(folder, [("2026-12-10T10:00:00", 50.0)])
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.data_dir = folder
        now = plugin.datetime(2026, 12, 10, 12, 0)
        with patch.object(plugin, "_london_wall_clock", return_value=now):
            slot = p.get_dashboard_history(24)["slots"][0]
        self.assertEqual(slot["start"], "2026-12-10T10:00:00")
        self.assertEqual(slot["t"], "2026-12-10T10:30:00")


if __name__ == "__main__":
    unittest.main()
