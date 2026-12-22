#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_shade_tool.py
# Description: The rules tools/shade_mask.py uses to choose which minutes may measure
#              the sky: when the inverter was turning sun away, and which readings
#              cannot be true, and what it makes of a sky it knows the answer to. Needs
#              numpy and pandas, which the plugin does not, so it lives apart from
#              tests/suite and runs in the workflow's last step.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.1

import os
import sys
import unittest

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools")))

import numpy as np                     # noqa: E402
import pandas as pd                    # noqa: E402
import shade_mask as tool              # noqa: E402

CAP_W = 4000.0
MINUTE = dict(pv1=1000.0, pv2=500.0, pv3=1500.0, pv4=300.0, soc=70.0, batt=0.0, grid=0.0)


def minutes(start="2027-05-06 16:00", count=1, **changes):
    index = pd.date_range(start, periods=count, freq="1min")
    return pd.DataFrame([{**MINUTE, **changes}] * count, index=index)


class HeldNowTests(unittest.TestCase):
    """batt is watts into the battery, grid is watts bought: selling is negative."""

    def held(self, **changes):
        return bool(tool.held_now(minutes(**changes), CAP_W).iloc[0])

    def test_a_sale_the_battery_is_topping_up_uses_all_the_sun(self):
        self.assertFalse(self.held(batt=-1500.0, grid=-4000.0))

    def test_export_at_the_limit_with_the_battery_idle_is_held(self):
        self.assertTrue(self.held(grid=-4000.0))

    def test_export_at_the_limit_while_charging_is_held(self):
        self.assertTrue(self.held(batt=2500.0, grid=-4000.0))

    def test_export_well_under_the_limit_is_not_held(self):
        self.assertFalse(self.held(grid=-3000.0))

    def test_a_full_battery_taking_nothing_is_held(self):
        self.assertTrue(self.held(soc=100.0))

    def test_a_full_battery_feeding_the_house_is_not(self):
        self.assertFalse(self.held(soc=100.0, batt=-600.0))

    def test_a_battery_with_room_is_not_held(self):
        self.assertFalse(self.held(batt=2500.0))

    def test_an_unknown_battery_does_not_clear_a_minute_at_the_limit(self):
        self.assertTrue(self.held(batt=float("nan"), grid=-4000.0))

    def test_a_full_battery_still_exporting_has_lost_no_sun(self):
        d = minutes(soc=100.0, grid=-2000.0)
        self.assertTrue(bool(tool.held_now(d, CAP_W).iloc[0]))
        self.assertFalse(bool(tool.held_now(d, CAP_W, full_battery=False).iloc[0]))
        at_the_limit = minutes(soc=100.0, grid=-4000.0)
        self.assertTrue(bool(tool.held_now(at_the_limit, CAP_W, full_battery=False).iloc[0]))

    def test_the_panels_switched_off_count_as_held_either_way(self):
        d = minutes(start="2026-10-25 14:30", batt=9900.0, grid=6000.0)
        self.assertTrue(bool(tool.held_now(d, CAP_W, full_battery=False).iloc[0]))

    def test_a_sale_in_the_mode_that_cuts_the_panels_is_held(self):
        self.assertTrue(self.held(start="2026-09-07 17:20", batt=-4400.0, grid=-4000.0))
        self.assertFalse(self.held(start="2026-09-08 17:20", batt=-4400.0, grid=-4000.0))

    def test_with_no_export_limit_only_a_full_battery_holds(self):
        self.assertFalse(bool(tool.held_now(minutes(grid=-4000.0), 0).iloc[0]))
        self.assertTrue(bool(tool.held_now(minutes(soc=100.0), 0).iloc[0]))


class HeldBackTests(unittest.TestCase):
    def test_the_minutes_either_side_go_with_a_held_one(self):
        d = minutes(count=21)
        d.iloc[10, d.columns.get_loc("grid")] = -4000.0
        flags = tool.held_back(d, CAP_W)
        self.assertEqual([i for i, held in enumerate(flags) if held],
                         list(range(10 - tool.HELD_MARGIN_MIN, 11 + tool.HELD_MARGIN_MIN)))
        self.assertTrue(flags.index.equals(d.index))


class GlitchTests(unittest.TestCase):
    def test_one_impossible_reading_costs_minutes_and_not_the_day(self):
        d = minutes(count=600)
        d.iloc[300, d.columns.get_loc("pv3")] = 90000.0
        left = tool.drop_glitches(d)
        self.assertEqual(len(left), 600 - (2 * tool.GLITCH_MARGIN_MIN + 1))
        self.assertLess(left.pv3.max(), 2000.0)

    def test_a_bright_edge_of_cloud_is_a_real_reading(self):
        south = next(c for c in tool.ARRAYS if c["name"] == "South")
        d = minutes(count=60, pv3=south["kwp"] * 1000 * 1.4)
        self.assertEqual(len(tool.drop_glitches(d)), 60)

    def test_an_empty_record_stays_empty(self):
        self.assertEqual(len(tool.drop_glitches(minutes(count=5).iloc[:0])), 0)


def clear_sky_days(days, lat=52.0, lon=0.0):
    """Minutes of perfectly clear days over open arrays, at a made-up place."""
    index = pd.DatetimeIndex([t for day in days for t in
                              pd.date_range(f"{day} 03:00", f"{day} 21:00", freq="1min")])
    d = pd.DataFrame({**{pv: 0.0 for pv in tool.STRINGS.values()}, "soc": 50.0, "batt": 500.0, "grid": 0.0},
                     index=index)
    d = tool.with_sun(d, lat, lon)
    dni, dhi = tool.clear_sky(d.el)
    for cfg in tool.ARRAYS:
        sky = dhi * (1 + np.cos(np.radians(cfg["tilt"]))) / 2
        d["sun " + cfg["name"]] = dni * tool.cos_series(d, cfg) * cfg["kwp"]
        d["sky " + cfg["name"]] = sky * cfg["kwp"]
        d[tool.STRINGS[cfg["name"]]] = d["sun " + cfg["name"]] + d["sky " + cfg["name"]]
    return d


def listed(days):
    return {pd.Timestamp(day).date() for day in days}


class PanelsOffTests(unittest.TestCase):
    """Selling from the battery first switches the panels off, whatever the sun."""
    DAYS = ("2027-05-10", "2027-05-12", "2027-05-14", "2027-05-16")

    def test_an_evening_with_the_panels_off_is_not_shade(self):
        d = clear_sky_days(self.DAYS)
        off = (d.index.hour >= 18) & (d.az > 285)
        self.assertGreater(int(off.sum()), 100)
        for pv in tool.STRINGS.values():
            d.loc[off, pv] = 16.0                      # what a string reads with the panels off
        grids, _used = tool.measure(d, listed(self.DAYS))
        cells = {(az, el): share for az, col in grids["West"].items() for el, share in col.items() if int(az) >= 285}
        self.assertEqual({cell: share for cell, share in cells.items() if share < 1.0}, {})
        self.assertIn("280", grids["West"])            # and the evening before it is measured, as open sky

    def test_a_roof_in_full_shade_on_a_clear_day_is_still_measured(self):
        days = ("2027-03-18", "2027-03-20", "2027-03-22")
        d = clear_sky_days(days)
        dark = (d.az >= 100) & (d.az < 120)
        for cfg in tool.ARRAYS:                        # the sky's own light and no sun, on every array
            d.loc[dark, tool.STRINGS[cfg["name"]]] = 0.6 * d["sky " + cfg["name"]]
        grids, _used = tool.measure(d, listed(days))
        for az in ("100", "105", "110", "115"):
            column = grids["East"][az]                 # above its lowest cells the builder fades it to open sky
            self.assertLess(column[min(column, key=int)], 0.1, az)


class SeasonTests(unittest.TestCase):
    """20 April and 22 August share a sun path: a bare tree in one, in leaf in the other."""
    BARE, LEAF = ("2027-04-18", "2027-04-20", "2027-04-22"), ("2026-08-21", "2026-08-23", "2026-08-25")

    def grid(self, season, days=None):
        d = clear_sky_days(days or self.BARE + self.LEAF).sort_index()
        tree = tool.in_leaf(d.index) & np.asarray((d.az >= 100) & (d.az < 120))
        d.loc[tree, "pv3"] = d["sky South"]
        return tool.measure(d, listed(self.BARE + self.LEAF), season=season)[0]["South"]

    def middle(self, grid):
        return float(np.median([share for az in ("100", "105", "110", "115") for share in grid[az].values()]))

    def test_each_season_measures_its_own_sky(self):
        self.assertLess(self.middle(self.grid("leaf")), 0.1)
        self.assertEqual(self.middle(self.grid("bare")), 1.0)

    def test_what_a_season_never_saw_is_filled_from_the_other(self):
        self.assertLess(self.middle(self.grid("bare", days=self.LEAF)), 0.1)

    def test_the_leafy_months(self):
        days = ["2027-05-09", "2027-05-10", "2027-10-31", "2027-11-01", "2027-01-15"]
        self.assertEqual(list(tool.in_leaf(pd.DatetimeIndex(days))), [False, True, True, False, False])


class HighSunTests(unittest.TestCase):
    def test_two_arrays_both_short_of_lit_at_high_sun_is_not_a_shadow(self):
        cfgs = {cfg["name"]: cfg for cfg in tool.ARRAYS}
        grids = {"South": {"185": {"34": 1.0, "46": 0.76}}, "West": {"185": {"46": 0.71}},
                 "East": {"185": {"46": 1.0}}, "NorthEast": {"150": {"20": 0.3}}}
        left = tool.drop_common_mode(grids, cfgs)
        self.assertEqual(left["South"], {"185": {"34": 1.0}})
        self.assertEqual(left["West"], {})
        self.assertEqual(left["East"], {"185": {"46": 1.0}})

    def test_one_array_alone_in_shade_at_high_sun_is_kept(self):
        cfgs = {cfg["name"]: cfg for cfg in tool.ARRAYS}
        grids = {"South": {"140": {"36": 0.6}}, "West": {"140": {"36": 1.0}}, "East": {}, "NorthEast": {}}
        self.assertEqual(tool.drop_common_mode(grids, cfgs)["South"], {"140": {"36": 0.6}})


if __name__ == "__main__":
    unittest.main()
