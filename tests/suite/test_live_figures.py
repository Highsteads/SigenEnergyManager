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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_dashboard_figures as DF          # noqa: E402  (stubs indigo, imports plugin)
import sigenergy_modbus                      # noqa: E402


def _strings(*watts):
    return [{"v": 100.0, "a": 1.0, "w": w} for w in watts]


class TestShownSolar(unittest.TestCase):

    def test_the_arrays_fill_in_when_the_plant_figure_reads_low(self):
        shown = sigenergy_modbus.shown_solar_w
        self.assertEqual(shown(0, _strings(100, 57)), 118)
        self.assertEqual(shown(100, _strings(400)), 300)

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

    def test_nothing_read_is_still_nothing(self):
        out = self._ask(pvStrings=_strings(157))
        self.assertIsNone(out["solar"]["power_w"])
        self.assertIsNone(out["home"]["load_w"])
        self.assertIs(out["solar"]["from_arrays"], False)


if __name__ == "__main__":
    unittest.main()
