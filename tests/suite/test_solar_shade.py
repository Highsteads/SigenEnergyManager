#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_solar_shade.py
# Description: The shade grid: where the sun is, what a grid says about a patch of
#              sky, what comes off an hour's irradiance, and how the forecast keeps
#              shaded figures apart from open-sky ones in its requests, caches and
#              records. No network: requests is replaced with a stub.
# Author:      CliveS & Claude Fable 5.2
# Date:        21-12-2026
# Version:     1.0

import json
import logging
import math
import os
import sys
import _tmpdirs
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))

import forecast_blend as fb            # noqa: E402
import openmeteo_forecast as omf       # noqa: E402
import solar_shade as ss               # noqa: E402
from openmeteo_forecast import OpenMeteoForecast   # noqa: E402

MODELS = fb.BLEND_MODELS
UK, IFS, AIFS = MODELS
LAT, LON = 54.0, 0.0                    # a made-up site on the Greenwich meridian
ARRAY = [{"name": "Only", "tilt": 30, "azimuth": 0, "kwp": 10.0, "shade": 1.0}]
TODAY = datetime(2026, 10, 30, 12, 0)
DAY_1 = "2026-10-30"


def _mask(cells, name="Only", tilt=30, azimuth=0, **extra):
    """A ShadeMask for one array from {bearing: {height: share}}."""
    data = {"version": ss.SHADE_MASK_VERSION, "az_step": 5, "el_step": 2,
            "data_from": "2026-08-13", "data_to": "2026-12-21",
            "arrays": {name: {"tilt": tilt, "azimuth": azimuth,
                              "cells": {str(a): {str(e): v for e, v in col.items()}
                                        for a, col in cells.items()}}}}
    data.update(extra)
    return ss.ShadeMask(data)


def _all_sky(share):
    """Every bearing answers `share` at every height (one cell, carried up)."""
    return {a: {0: share} for a in range(0, 360, 5)}


DARK    = _all_sky(0.0)                                   # nothing gets through
MORNING = {a: {0: 0.0} for a in range(0, 180, 5)}         # shaded while the sun is east of south


# ============================================================
# The sun
# ============================================================

class TestSunPosition(unittest.TestCase):

    def _noon(self, day):
        """(height, bearing, minute) at the sun's highest that day at LAT, LON."""
        best = None
        for minute in range(11 * 60, 13 * 60):
            h, b = ss.sun_position(day + timedelta(minutes=minute), LAT, LON)
            if best is None or h > best[0]:
                best = (h, b, minute)
        return best

    def test_midwinter_noon_height(self):
        h, b, _ = self._noon(datetime(2026, 12, 21))
        self.assertAlmostEqual(h, 90 - LAT - 23.44, delta=0.1)
        self.assertAlmostEqual(b, 180.0, delta=1.0)

    def test_midsummer_noon_height(self):
        h, b, _ = self._noon(datetime(2026, 6, 21))
        self.assertAlmostEqual(h, 90 - LAT + 23.44, delta=0.1)
        self.assertAlmostEqual(b, 180.0, delta=2.0)

    def test_noon_follows_the_equation_of_time(self):
        # Early November the sun is about 16 minutes fast; mid February 14 slow.
        self.assertAlmostEqual(self._noon(datetime(2026, 11, 3))[2], 12 * 60 - 16, delta=2)
        self.assertAlmostEqual(self._noon(datetime(2026, 2, 11))[2], 12 * 60 + 14, delta=2)

    def test_equinox_sunrise_is_due_east(self):
        h, b = ss.sun_position(datetime(2026, 3, 20, 6, 8), LAT, LON)
        self.assertAlmostEqual(h, 0.0, delta=1.0)
        self.assertAlmostEqual(b, 90.0, delta=1.5)

    def test_longitude_moves_the_clock(self):
        # 15 degrees west is one hour later.
        here = ss.sun_position(datetime(2026, 5, 1, 10, 0), LAT, 0.0)
        west = ss.sun_position(datetime(2026, 5, 1, 11, 0), LAT, -15.0)
        self.assertAlmostEqual(here[0], west[0], delta=0.02)
        self.assertAlmostEqual(here[1], west[1], delta=0.02)

    def test_down_at_midnight(self):
        self.assertLess(ss.sun_position(datetime(2026, 12, 21, 0, 0), LAT, LON)[0], -50)

    def test_an_aware_datetime_is_read_in_utc(self):
        from datetime import timezone
        naive = ss.sun_position(datetime(2026, 7, 1, 9, 0), LAT, LON)
        aware = ss.sun_position(datetime(2026, 7, 1, 10, 0, tzinfo=timezone(timedelta(hours=1))),
                                LAT, LON)
        self.assertEqual(naive, aware)


class TestGeometry(unittest.TestCase):

    def test_open_meteo_azimuth_to_compass(self):
        for azimuth, compass in ((0, 180), (-13, 167), (77, 257), (-103, 77), (-118, 62),
                                 (180, 0), (-180, 0)):
            self.assertAlmostEqual(ss.panel_bearing(azimuth), compass)

    def test_square_on_edge_on_and_behind(self):
        self.assertAlmostEqual(ss.cos_incidence(60, 180, 30, 180), 1.0)
        self.assertAlmostEqual(ss.cos_incidence(0, 90, 90, 180), 0.0, places=9)
        self.assertLess(ss.cos_incidence(10, 0, 30, 180), 0.0)

    def test_a_flat_array_sees_the_sine_of_the_height(self):
        self.assertAlmostEqual(ss.cos_incidence(25, 123, 0, 180), math.sin(math.radians(25)))


# ============================================================
# The grid
# ============================================================

class TestMaskFile(unittest.TestCase):

    def _data(self, **change):
        data = {"version": ss.SHADE_MASK_VERSION, "az_step": 5, "el_step": 2,
                "arrays": {"Only": {"tilt": 30, "azimuth": 0, "cells": {"180": {"10": 0.5}}}}}
        data.update(change)
        return data

    def test_a_good_file_loads(self):
        self.assertEqual(ss.ShadeMask(self._data()).transmission("Only", 181, 10.5), 0.5)

    def test_a_damaged_file_costs_the_shade_and_never_the_start(self):
        # A number too long for a float raises OverflowError, an "Infinity" step
        # raises it too, and brackets nested too deep raise RecursionError. None
        # of them is a ValueError, and the plugin loads the grid unguarded.
        folder = _tmpdirs.mkdtemp()
        cases = {
            "long.json":  '{"version": %d, "az_step": 5, "el_step": 2, "arrays": {"Only": '
                          '{"tilt": 30, "azimuth": 0, "cells": {"180": {"10": 1%s}}}}}'
                          % (ss.SHADE_MASK_VERSION, "0" * 400),
            "inf.json":   '{"version": %d, "az_step": Infinity, "el_step": 2, "arrays": {}}'
                          % ss.SHADE_MASK_VERSION,
            "deep.json":  "[" * 100000,
            "list.json":  "[1, 2, 3]",
            "text.json":  "not json at all",
        }
        for name, text in cases.items():
            path = os.path.join(folder, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            mask, why = ss.load_mask(path)
            self.assertIsNone(mask, name)
            self.assertIn("cannot be read", why, name)
            self.assertLess(len(why), 250, name)
        self.assertEqual(ss.load_mask(os.path.join(folder, "absent.json")),
                         (None, "the grid file is missing"))

    def test_another_version_is_refused(self):
        with self.assertRaises(ValueError):
            ss.ShadeMask(self._data(version=ss.SHADE_MASK_VERSION + 1))

    def test_bad_steps_are_refused(self):
        with self.assertRaises(ValueError):
            ss.ShadeMask(self._data(az_step=0))

    def test_no_arrays_is_refused(self):
        with self.assertRaises(ValueError):
            ss.ShadeMask(self._data(arrays={}))

    def test_a_cell_outside_nought_to_one_is_refused(self):
        for bad in (1.2, -0.1, float("nan")):
            arrays = {"Only": {"tilt": 30, "azimuth": 0, "cells": {"180": {"10": bad}}}}
            with self.assertRaises(ValueError):
                ss.ShadeMask(self._data(arrays=arrays))

    def test_load_mask_says_why_not(self):
        folder = _tmpdirs.mkdtemp()
        mask, why = ss.load_mask(os.path.join(folder, "none.json"))
        self.assertIsNone(mask)
        self.assertIn("missing", why)
        broken = os.path.join(folder, "broken.json")
        with open(broken, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        mask, why = ss.load_mask(broken)
        self.assertIsNone(mask)
        self.assertIn("cannot be read", why)
        wrong = os.path.join(folder, "wrong.json")
        with open(wrong, "w", encoding="utf-8") as fh:
            json.dump(self._data(version=99), fh)
        self.assertIsNone(ss.load_mask(wrong)[0])


class TestProblems(unittest.TestCase):

    def test_the_same_geometry_fits(self):
        self.assertEqual(_mask(DARK).problems(ARRAY), [])

    def test_an_array_without_a_grid(self):
        got = _mask(DARK).problems(ARRAY + [{"name": "Other", "tilt": 30, "azimuth": 0}])
        self.assertEqual(len(got), 1)
        self.assertIn("Other", got[0])

    def test_a_grid_measured_at_another_tilt_or_bearing(self):
        self.assertEqual(len(_mask(DARK, tilt=35).problems(ARRAY)), 1)
        self.assertEqual(len(_mask(DARK, azimuth=5).problems(ARRAY)), 1)

    def test_an_array_with_no_tilt_does_not_fit(self):
        self.assertEqual(len(_mask(DARK).problems([{"name": "Only", "azimuth": 0}])), 1)


class TestTransmission(unittest.TestCase):

    def setUp(self):
        self.mask = _mask({180: {10: 0.2, 12: 0.4, 20: 0.9}, 355: {4: 0.3}})

    def test_the_cell_the_sun_is_in(self):
        self.assertEqual(self.mask.transmission("Only", 180.0, 10.0), 0.2)
        self.assertEqual(self.mask.transmission("Only", 184.9, 11.9), 0.2)
        self.assertEqual(self.mask.transmission("Only", 182.0, 12.0), 0.4)

    def test_below_the_lowest_cell_takes_the_lowest(self):
        self.assertEqual(self.mask.transmission("Only", 180, 3), 0.2)

    def test_above_the_highest_cell_takes_the_highest(self):
        self.assertEqual(self.mask.transmission("Only", 180, 55), 0.9)

    def test_a_gap_takes_the_nearest_and_the_lower_of_two(self):
        self.assertEqual(self.mask.transmission("Only", 180, 14.5), 0.4)   # 14: nearest 12
        self.assertEqual(self.mask.transmission("Only", 180, 18.5), 0.9)   # 18: nearest 20
        self.assertEqual(self.mask.transmission("Only", 180, 16.5), 0.4)   # 16: 12 and 20 tie

    def test_a_bearing_never_seen_is_open_sky(self):
        self.assertEqual(self.mask.transmission("Only", 175, 10), 1.0)
        self.assertEqual(self.mask.transmission("Only", 185, 10), 1.0)

    def test_an_array_never_measured_is_open_sky(self):
        self.assertEqual(self.mask.transmission("Other", 180, 10), 1.0)

    def test_the_bearing_wraps(self):
        self.assertEqual(self.mask.transmission("Only", 359.9, 4), 0.3)
        self.assertEqual(self.mask.transmission("Only", 719.0, 4), 0.3)
        self.assertEqual(self.mask.transmission("Only", -1.0, 4), 0.3)


class TestBlocked(unittest.TestCase):

    NOON = datetime(2026, 6, 21, 12, 30)      # the hour 11:30 to 12:30 UTC

    def _mean_cos(self, hour_end):
        total = 0.0
        for minutes in ss.SUB_STEPS_MIN:
            h, b = ss.sun_position(hour_end - timedelta(minutes=minutes), LAT, LON)
            if h > 0:
                total += max(ss.cos_incidence(h, b, 30, 180), 0.0)
        return total / len(ss.SUB_STEPS_MIN)

    def test_open_sky_blocks_nothing(self):
        self.assertEqual(_mask(_all_sky(1.0)).blocked(ARRAY[0], self.NOON, LAT, LON), 0.0)
        self.assertEqual(_mask({}).blocked(ARRAY[0], self.NOON, LAT, LON), 0.0)

    def test_a_dark_sky_blocks_the_whole_beam_on_the_array(self):
        got = _mask(DARK).blocked(ARRAY[0], self.NOON, LAT, LON)
        self.assertAlmostEqual(got, self._mean_cos(self.NOON), places=9)
        self.assertGreater(got, 0.9)          # midsummer noon is nearly square-on at 30 degrees

    def test_half_shade_blocks_half(self):
        full = _mask(DARK).blocked(ARRAY[0], self.NOON, LAT, LON)
        half = _mask(_all_sky(0.5)).blocked(ARRAY[0], self.NOON, LAT, LON)
        self.assertAlmostEqual(half, full / 2, places=9)

    def test_nothing_at_night(self):
        self.assertEqual(_mask(DARK).blocked(ARRAY[0], datetime(2026, 6, 21, 1, 0), LAT, LON), 0.0)

    def test_nothing_from_a_sun_below_the_horizon_in_front_of_the_array(self):
        # 5pm on the shortest day: the sun is about 8 degrees down in the
        # south-west, which a steep west-facing array still "faces".
        west = dict(ARRAY[0], tilt=60, azimuth=90)
        when = datetime(2026, 12, 21, 17, 30)
        height, bearing = ss.sun_position(when - timedelta(minutes=30), LAT, LON)
        self.assertLess(height, -3)
        self.assertGreater(ss.cos_incidence(height, bearing, 60, 270), 0.3)
        self.assertEqual(_mask(DARK, tilt=60, azimuth=90).blocked(west, when, LAT, LON), 0.0)

    def test_nothing_with_the_sun_behind_the_array(self):
        north = dict(ARRAY[0], azimuth=180)            # faces due north
        mask = _mask(DARK, azimuth=180)
        self.assertEqual(mask.blocked(north, datetime(2026, 12, 21, 12, 30), LAT, LON), 0.0)

    def test_shade_in_the_east_cuts_the_morning_only(self):
        mask = _mask(MORNING)
        self.assertGreater(mask.blocked(ARRAY[0], datetime(2026, 7, 1, 10, 0), LAT, LON), 0.5)
        self.assertEqual(mask.blocked(ARRAY[0], datetime(2026, 7, 1, 14, 0), LAT, LON), 0.0)

    def test_an_hour_that_straddles_the_shade_is_cut_in_part(self):
        # Solar noon on 1 July is about 12:04 UTC here, so 11:30-12:30 is half and half.
        mask = _mask(MORNING)
        whole = _mask(DARK).blocked(ARRAY[0], datetime(2026, 7, 1, 12, 30), LAT, LON)
        part = mask.blocked(ARRAY[0], datetime(2026, 7, 1, 12, 30), LAT, LON)
        self.assertGreater(part, 0.3 * whole)
        self.assertLess(part, 0.8 * whole)


class TestShadedIrradiance(unittest.TestCase):

    def test_none_stays_none(self):
        self.assertIsNone(ss.shaded_irradiance(None, 500, 100, 0.5, 30))

    def test_nothing_blocked_changes_nothing(self):
        self.assertEqual(ss.shaded_irradiance(400.0, 600.0, 80.0, 0.0, 30), 400.0)

    def test_no_direct_or_diffuse_figure_changes_nothing(self):
        self.assertEqual(ss.shaded_irradiance(400.0, None, 80.0, 0.5, 30), 400.0)
        self.assertEqual(ss.shaded_irradiance(400.0, 600.0, None, 0.5, 30), 400.0)
        self.assertEqual(ss.shaded_irradiance(400.0, "x", 80.0, 0.5, 30), 400.0)
        self.assertEqual(ss.shaded_irradiance(400.0, float("nan"), 80.0, 0.5, 30), 400.0)

    def test_the_blocked_beam_comes_off(self):
        self.assertAlmostEqual(ss.shaded_irradiance(400.0, 600.0, 20.0, 0.25, 30), 250.0)

    def test_never_below_the_diffuse_light_on_the_array(self):
        floor = 80.0 * (1 + math.cos(math.radians(30))) / 2
        self.assertAlmostEqual(ss.shaded_irradiance(400.0, 900.0, 80.0, 0.9, 30), floor)

    def test_never_above_what_went_in(self):
        self.assertEqual(ss.shaded_irradiance(50.0, 900.0, 300.0, 0.9, 30), 50.0)

    def test_a_dull_hour_loses_nothing(self):
        self.assertEqual(ss.shaded_irradiance(60.0, 0.0, 60.0, 0.9, 30), 60.0)

    def test_never_negative_and_garbage_is_bounded(self):
        self.assertEqual(ss.shaded_irradiance(-5.0, 600.0, 0.0, 0.5, 30), 0.0)
        self.assertEqual(ss.shaded_irradiance(400.0, -600.0, 0.0, 0.5, 30), 400.0)
        self.assertEqual(ss.shaded_irradiance(9e9, 0.0, 0.0, 0.5, 30), ss.IRRADIANCE_MAX_WM2)


class TestHourEnd(unittest.TestCase):

    def test_winter_and_summer_clocks(self):
        label = datetime(2026, 7, 1, 12, 0)
        self.assertEqual(ss.hour_end_utc(label, timedelta(hours=1)), datetime(2026, 7, 1, 11, 0))
        self.assertEqual(ss.hour_end_utc(label, timedelta(0)), label)

    def test_unknown_is_none(self):
        self.assertIsNone(ss.hour_end_utc(None, timedelta(0)))
        self.assertIsNone(ss.hour_end_utc(datetime(2026, 7, 1, 12, 0), None))


# ============================================================
# The grid that ships
# ============================================================

class TestBundledGrid(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.mask, cls.why = ss.load_mask()

    def test_it_loads_and_fits_the_arrays_the_forecast_models(self):
        self.assertIsNotNone(self.mask, self.why)
        self.assertEqual(self.mask.problems(omf.ARRAYS), [])

    def test_every_array_has_a_grid_with_lit_and_shaded_sky(self):
        for cfg in omf.ARRAYS:
            cells = [v for _h, col in self.mask.arrays[cfg["name"]]["grid"].values()
                     for v in col.values()]
            self.assertGreater(len(cells), 100, cfg["name"])
            self.assertGreater(sum(1 for v in cells if v == 1.0), 50, cfg["name"])
            self.assertGreater(sum(1 for v in cells if v < 0.5), 10, cfg["name"])

    def test_the_south_arrays_low_winter_sun_is_shaded_morning_and_afternoon(self):
        # What the per-string history showed in November and December 2026.
        self.assertLess(self.mask.transmission("South", 140, 8), 0.5)
        self.assertLess(self.mask.transmission("South", 208, 8), 0.5)

    def test_no_high_patch_of_sky_shades_two_differently_facing_arrays(self):
        # A grid built without leaving out the minutes the inverter was at its
        # export limit read "half the beam blocked" at midday in August and
        # September on the South and West arrays alike. Every string drops
        # together when the inverter turns solar away, and that looks exactly
        # like shade. A real shadow at 34 degrees of sun or more does not fall
        # on two roofs facing over 60 degrees apart at once, and a wrong cell at
        # the top of a column is carried upward for the whole summer.
        arrays = self.mask.arrays
        names  = sorted(arrays)
        clashes = []
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                apart = abs(ss.panel_bearing(arrays[a]["azimuth"])
                            - ss.panel_bearing(arrays[b]["azimuth"])) % 360
                if min(apart, 360 - apart) < 60:
                    continue
                for az, (heights, cells) in arrays[a]["grid"].items():
                    other = arrays[b]["grid"].get(az)
                    for el in heights:
                        if (el >= 34 and other and el in other[1]
                                and cells[el] < 0.7 and other[1][el] < 0.7):
                            clashes.append((a, b, az, el))
        self.assertEqual(clashes, [])

    def test_the_summer_noon_sun_is_not_shaded_on_the_strength_of_one_cell(self):
        # Due south at midsummer noon. The first grid stops below this, so the
        # top cell of the column is carried up and must be an open one. A grid
        # rebuilt with the summer in it has measured this sky, and may read a
        # little under open, but nothing stands that high over these two roofs.
        for name in ("South", "West"):
            grid = self.mask.arrays[name]["grid"]
            for bearing in (167, 172, 177, 182, 187, 192):
                through  = self.mask.transmission(name, bearing, 58)
                measured = any(heights[-1] >= 56 for b, (heights, _c) in grid.items()
                               if abs(b - bearing) <= 5)
                if measured:
                    self.assertGreaterEqual(through, 0.7, (name, bearing))
                else:
                    self.assertEqual(through, 1.0, (name, bearing))

    def test_a_column_seen_only_near_the_horizon_does_not_shade_the_sky_above(self):
        # The builder fades a thin column to open sky (tools/shade_mask.py,
        # fade_thin_columns). Before it did, the West array's column at bearing
        # 280 stopped at 4 degrees with a sixth of the beam through, and that
        # was carried up into every June evening.
        thin = 0
        for name, held in self.mask.arrays.items():
            for bearing, (heights, cells) in held["grid"].items():
                if heights[-1] < 20:
                    self.assertEqual(cells[heights[-1]], 1.0, (name, bearing))
                # A faded column ends in the open cell the builder wrote for it.
                if 20 <= heights[-1] < 30 and cells[heights[-1]] == 1.0:
                    thin += any(v < 1.0 for v in cells.values())
        if self.mask.version == 1:       # what the first grid held there, and no other need
            self.assertGreater(thin, 0)                    # the rule had something to do
            self.assertLess(self.mask.transmission("West", 282, 5), 0.5)     # the skyline itself
            for height in (16, 20, 30, 50):
                self.assertEqual(self.mask.transmission("West", 282, height), 1.0, height)

    # A rebuilt grid is a new scale: records made on the old one must stop
    # counting, and they do only if SHADE_MASK_VERSION moves with the file.
    # Rebuild the grid, raise the version, then put the new digest here.
    GRID_FOR_VERSION = {1: "693df94895e0dc44393113b37b7c6ace7f7d54d36b8c2e4f4df1a48d711d575b"}

    def test_a_rebuilt_grid_cannot_keep_the_old_version_number(self):
        import hashlib
        path = os.path.join(os.path.dirname(os.path.abspath(ss.__file__)), ss.MASK_FILE)
        with open(path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        self.assertEqual(self.GRID_FOR_VERSION.get(ss.SHADE_MASK_VERSION), digest,
                         "shade_mask.json has changed: raise SHADE_MASK_VERSION in "
                         "solar_shade.py and record the new digest against it here")
        self.assertEqual(self.mask.version, ss.SHADE_MASK_VERSION)

    def test_the_file_holds_no_coordinates(self):
        path = os.path.join(os.path.dirname(os.path.abspath(ss.__file__)), ss.MASK_FILE)
        with open(path, encoding="utf-8") as fh:
            text = fh.read().lower()
        for word in ("lat", "lon"):
            self.assertNotIn(f'"{word}', text)


# ============================================================
# The forecast
# ============================================================

class _Response:

    def __init__(self, body, status=200):
        self.status_code = status
        self._body       = body
        self.text        = "stub"

    def json(self):
        return self._body


class _Requests:
    """Answers the default, the multi-model and the archive calls from canned figures.

    Every field asked for is answered, and only those, so a request that forgot
    to ask for the direct beam gets none and the shade has nothing to work on.
    """

    class exceptions:
        Timeout = ChunkedEncodingError = ConnectionError = type("E", (Exception,), {})

    # The beam is strong enough that a dark sky takes every sunny hour of an
    # autumn day down to its diffuse floor, low morning sun included.
    def __init__(self, gti=400.0, dni=1400.0, dhi=50.0, offset=0):
        self.values = {omf.FIELD_GTI: gti, omf.FIELD_DNI: dni, omf.FIELD_DHI: dhi}
        self.offset = offset
        self.calls  = []            # (url, params)

    @staticmethod
    def _times(start, days):
        begin = datetime.strptime(start, "%Y-%m-%d")
        return [(begin + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(24 * days)]

    def _series(self, field, times):
        return [self.values[field] if 9 <= int(t[11:13]) <= 15 else 0.0 for t in times]

    def get(self, url, params=None, timeout=None):
        params = dict(params or {})
        self.calls.append((url, params))
        archive = url == omf.PREVIOUS_RUNS_URL
        if archive:
            times = [t for t in self._times(params["start_date"], 70)
                     if t[:10] <= params["end_date"]]
        else:
            times = self._times(DAY_1, 6)
        hourly = {"time": times}
        models = params["models"].split(",") if "models" in params else [None]
        for asked in params["hourly"].split(","):
            field = asked.replace("_previous_day1", "")
            for model in models:
                hourly[asked + (f"_{model}" if model else "")] = self._series(field, times)
        body = {"hourly": hourly}
        if self.offset is not None:
            body["utc_offset_seconds"] = self.offset
        return _Response(body)

    def asked(self, url, with_models):
        return [p["hourly"] for u, p in self.calls if u == url and ("models" in p) == with_models]


class _Base(unittest.TestCase):

    def setUp(self):
        self.dir    = _tmpdirs.mkdtemp()
        self.stub   = _Requests()
        self._saved = (omf.requests, omf.REQUESTS_AVAILABLE, omf.PERFORMANCE_RATIO,
                       ss.APPLY_SHADE_MASK)
        omf.requests, omf.REQUESTS_AVAILABLE, omf.PERFORMANCE_RATIO = self.stub, True, 1.0

    def tearDown(self):
        (omf.requests, omf.REQUESTS_AVAILABLE, omf.PERFORMANCE_RATIO,
         ss.APPLY_SHADE_MASK) = self._saved

    def _write(self, name, obj):
        with open(os.path.join(self.dir, name), "w", encoding="utf-8") as fh:
            json.dump(obj, fh)

    def _read(self, name):
        with open(os.path.join(self.dir, name), encoding="utf-8") as fh:
            return json.load(fh)

    def make(self, mask=None, models=(), now=TODAY, arrays=ARRAY, logger=None):
        f = OpenMeteoForecast(self.dir, latitude=LAT, longitude=LON, arrays=arrays,
                              optimiser_file=os.path.join(self.dir, "optimiser.json"),
                              blend_models=models, shade_mask=mask, logger=logger)
        f._now_local = lambda: now
        return f

    # Seven sunny hours a day in the stub, 10 kWp, PR 1.0.
    OPEN_DAY  = 7 * 0.400 * 10.0
    FLOOR_DAY = 7 * (0.050 * (1 + math.cos(math.radians(30))) / 2) * 10.0


class TestWithoutAGrid(_Base):

    def test_nothing_about_the_requests_or_the_figures_changes(self):
        got = self.make(models=MODELS).fetch_forecast(force=True)
        self.assertEqual(set(self.stub.asked(omf.OPENMETEO_URL, False)), {omf.FIELD_GTI})
        self.assertEqual(set(self.stub.asked(omf.OPENMETEO_URL, True)), {omf.FIELD_GTI})
        self.assertAlmostEqual(got["todayKwh"], self.OPEN_DAY, places=1)
        self.assertEqual(got["shadeMask"], 0)

    def test_nothing_it_writes_is_marked(self):
        self.make(models=MODELS).fetch_forecast(force=True)
        self.assertNotIn("shade", self._read("openmeteo_cache_Only.json"))
        self.assertNotIn("shade", self._read("openmeteo_models_Only.json"))
        self.assertNotIn("shade", self._read("morning_baseline.json"))

    def test_the_switch_turns_a_good_grid_off(self):
        ss.APPLY_SHADE_MASK = False
        f = self.make(mask=_mask(DARK))
        self.assertEqual(f._shade_tag, 0)
        self.assertAlmostEqual(f.fetch_forecast(force=True)["todayKwh"], self.OPEN_DAY, places=1)

    def test_a_grid_that_does_not_fit_is_not_used_and_says_so(self):
        with self.assertLogs("shade-test", level="INFO") as logs:
            f = self.make(mask=_mask(DARK, tilt=45), logger=logging.getLogger("shade-test"))
        self.assertEqual(f._shade_tag, 0)
        said = [r for r in logs.records if "not being used" in r.getMessage()]
        self.assertEqual(len(said), 1)
        # Another house's arrays is the normal case for the bundled grid, so
        # this is said plainly and never in red.
        self.assertEqual(said[0].levelno, logging.INFO)
        self.assertAlmostEqual(f.fetch_forecast(force=True)["todayKwh"], self.OPEN_DAY, places=1)


class TestWithAGrid(_Base):

    def test_it_asks_for_the_beam_and_the_diffuse_light_everywhere(self):
        self._write("openmeteo_accuracy_records.json", [
            {"date": (datetime(2026, 10, 1) + timedelta(days=i)).strftime("%Y-%m-%d"),
             "actual_kwh": 8.0, "forecast_kwh": 8.0} for i in range(20)])
        self.make(mask=_mask(DARK), models=MODELS).fetch_forecast(force=True)
        want = ",".join((omf.FIELD_GTI, omf.FIELD_DNI, omf.FIELD_DHI))
        self.assertEqual(set(self.stub.asked(omf.OPENMETEO_URL, False)), {want})
        self.assertEqual(set(self.stub.asked(omf.OPENMETEO_URL, True)), {want})
        self.assertEqual(set(self.stub.asked(omf.PREVIOUS_RUNS_URL, True)),
                         {",".join(f + "_previous_day1" for f in want.split(","))})

    def test_a_dark_sky_leaves_only_the_diffuse_light(self):
        got = self.make(mask=_mask(DARK)).fetch_forecast(force=True)
        self.assertAlmostEqual(got["todayKwh"], self.FLOOR_DAY, places=1)
        self.assertLess(got["todayKwh"], 0.2 * self.OPEN_DAY)
        self.assertEqual(got["shadeMask"], ss.SHADE_MASK_VERSION)

    def test_the_open_sky_day_is_kept_beside_the_shaded_one(self):
        # The bank-first threshold was measured on open-sky kWh (5.153.0).
        got = self.make(mask=_mask(DARK)).fetch_forecast(force=True)
        self.assertAlmostEqual(got["todayKwh"], self.FLOOR_DAY, places=1)
        self.assertAlmostEqual(got["openSkyTodayKwh"], self.OPEN_DAY, places=1)
        self.assertAlmostEqual(omf.open_sky_today_kwh(got), self.OPEN_DAY, places=1)

    def test_the_open_sky_day_survives_the_cache(self):
        self.make(mask=_mask(DARK)).fetch_forecast(force=True)
        calls = len(self.stub.calls)
        again = self.make(mask=_mask(DARK))
        got = again._fetch_all_arrays()
        self.assertEqual(len(self.stub.calls), calls)          # served from the disk cache
        self.assertAlmostEqual(got["todayKwh"], self.FLOOR_DAY, places=1)
        self.assertAlmostEqual(got["openSkyTodayKwh"], self.OPEN_DAY, places=1)

    def test_without_a_grid_the_two_are_the_same_figure(self):
        got = self.make().fetch_forecast(force=True)
        self.assertEqual(got["openSkyTodayKwh"], got["todayKwh"])
        self.assertEqual(len(self._read("openmeteo_cache_Only.json")["data"][0]), 2)

    def test_reading_the_open_sky_day(self):
        read = omf.open_sky_today_kwh
        self.assertEqual(read({"todayKwh": 30.0, "openSkyTodayKwh": 34.5}), 34.5)
        self.assertEqual(read({"todayKwh": 30.0}), 30.0)        # made before 5.153.0
        self.assertEqual(read({"todayKwh": 30.0, "openSkyTodayKwh": None}), 30.0)
        self.assertEqual(read({"todayKwh": 30.0, "openSkyTodayKwh": "soon"}), 30.0)
        self.assertEqual(read({"todayKwh": 30.0, "openSkyTodayKwh": True}), 30.0)
        self.assertEqual(read({"todayKwh": 0.0, "openSkyTodayKwh": 0.0}), 0.0)
        self.assertEqual(read({"correctedTodayKwh": 40.0}), 0.0)   # never the corrected one
        self.assertEqual(read({}), 0.0)
        self.assertEqual(read(None), 0.0)

    def test_a_dull_day_is_left_alone(self):
        self.stub.values[omf.FIELD_DNI] = 0.0
        got = self.make(mask=_mask(DARK)).fetch_forecast(force=True)
        self.assertAlmostEqual(got["todayKwh"], self.OPEN_DAY, places=1)

    def test_open_sky_in_the_grid_changes_nothing(self):
        got = self.make(mask=_mask(_all_sky(1.0))).fetch_forecast(force=True)
        self.assertAlmostEqual(got["todayKwh"], self.OPEN_DAY, places=1)

    def test_the_blend_models_are_shaded_too(self):
        f = self.make(mask=_mask(DARK), models=MODELS)
        got = f.fetch_forecast(force=True)
        for model in MODELS:
            self.assertAlmostEqual(got["modelDayKwh"][DAY_1][model], self.FLOOR_DAY, places=1)

    def test_shade_in_the_east_cuts_the_morning_hours_and_no_others(self):
        got = self.make(mask=_mask(MORNING)).fetch_forecast(force=True)
        hours = got["_hourly_p50_today"]
        self.assertLess(hours[f"{DAY_1} 09:00:00"], 1000)       # 9-10am, sun in the east
        self.assertEqual(hours[f"{DAY_1} 13:00:00"], 4000)      # 1-2pm, sun in the west

    def test_the_hour_is_placed_by_the_replys_own_clock(self):
        # In July the labels are an hour ahead of UTC. The figure labelled 12:00
        # is for 10:00 to 11:00 UTC, with the sun east of south; the one
        # labelled 14:00 is for 12:00 to 13:00 UTC, with it west (solar noon is
        # about 12:04 UTC, so 4 of those 60 minutes are still east).
        f = self.make(mask=_mask(MORNING))
        times = ["2026-07-01T12:00", "2026-07-01T14:00"]
        summer = f._shaded(ARRAY[0], times, [400.0, 400.0], [600.0, 600.0], [0.0, 0.0],
                           timedelta(hours=1))
        self.assertEqual(summer[0], 0.0)
        self.assertGreater(summer[1], 380.0)
        # Read on a UTC clock the 14:00 label would be 13:00-14:00, well clear.
        self.assertEqual(f._shaded(ARRAY[0], times[1:], [400.0], [600.0], [0.0],
                                   timedelta(0)), [400.0])

    def test_the_replys_stated_clock_comes_first(self):
        f = self.make(mask=_mask(DARK))
        saved = omf._solar_shape.reply_offset
        omf._solar_shape.reply_offset = lambda _at: timedelta(hours=5)
        try:
            self.assertEqual(f._reply_clock({"utc_offset_seconds": 3600}), timedelta(hours=1))
            self.assertEqual(f._reply_clock({"utc_offset_seconds": 0}), timedelta(0))
            for unusable in ({}, {"utc_offset_seconds": None}, {"utc_offset_seconds": True},
                             {"utc_offset_seconds": "soon"}, None):
                self.assertEqual(f._reply_clock(unusable), timedelta(hours=5))
        finally:
            omf._solar_shape.reply_offset = saved

    def test_a_gap_stays_a_gap(self):
        f = self.make(mask=_mask(DARK))
        got = f._shaded(ARRAY[0], ["2026-07-01T12:00", "2026-07-01T13:00"], [None, 400.0],
                        [600.0, 600.0], [0.0, 0.0], timedelta(0))
        self.assertIsNone(got[0])
        self.assertEqual(got[1], 0.0)

    def test_a_reply_without_the_beam_series_is_refused_not_passed_as_shaded(self):
        # It used to come back untouched and be stored with the shaded mark.
        f = self.make(mask=_mask(DARK))
        label = ["2026-07-01T12:00"]
        for dni, dhi in (([], []), ([600.0], []), ([], [50.0]), ([600.0, 600.0], [50.0])):
            with self.assertRaises(ValueError):
                f._shaded(ARRAY[0], label, [400.0], dni, dhi, timedelta(0))
        # Without a grid nothing is asked of those series at all.
        self.assertEqual(self.make()._shaded(ARRAY[0], label, [400.0], [], [], timedelta(0)),
                         [400.0])

    def test_a_sunny_hour_with_no_beam_or_diffuse_figure_becomes_a_gap(self):
        f = self.make(mask=_mask(DARK))
        times = ["2026-07-01T11:00", "2026-07-01T12:00", "2026-07-01T13:00",
                 "2026-07-01T14:00", "2026-07-01T15:00", "2026-07-01T02:00"]
        got = f._shaded(ARRAY[0], times, [400.0] * 5 + [0.0],
                        [None, 600.0, float("nan"), "x", 600.0, None],
                        [50.0, None, 50.0, 50.0, 50.0, None], timedelta(0))
        self.assertEqual(got[:4], [None, None, None, None])
        self.assertIsNotNone(got[4])
        self.assertLess(got[4], 100.0)          # shaded, as its figures allow
        self.assertEqual(got[5], 0.0)           # darkness needs no beam figure

    def _one_field_short(self, field, with_models):
        """Make the stub leave one field out of every reply of one kind."""
        real = self.stub.get

        def get(url, params=None, timeout=None):
            reply = real(url, params=params, timeout=timeout)
            if ("models" in (params or {})) == with_models:
                for key in [k for k in reply._body["hourly"] if k.startswith(field)]:
                    del reply._body["hourly"][key]
            return reply
        self.stub.get = get

    def test_a_default_reply_without_the_beam_is_a_failed_fetch(self):
        self._one_field_short(omf.FIELD_DNI, with_models=False)
        got = self.make(mask=_mask(DARK)).fetch_forecast(force=True)
        self.assertNotEqual(got["forecastStatus"], "OK")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "openmeteo_cache_Only.json")))

    def test_an_archive_reply_without_the_beam_seeds_nothing(self):
        # The seed is where the models' scales come from. Shaded rows and
        # unshaded ones under one mark would set them wrong for 45 days.
        real = self.stub.get

        def get(url, params=None, timeout=None):
            reply = real(url, params=params, timeout=timeout)
            if url == omf.PREVIOUS_RUNS_URL:
                for key in [k for k in reply._body["hourly"] if k.startswith(omf.FIELD_DNI)]:
                    del reply._body["hourly"][key]
            return reply
        self.stub.get = get
        self._write("openmeteo_accuracy_records.json", [
            {"date": (datetime(2026, 10, 1) + timedelta(days=i)).strftime("%Y-%m-%d"),
             "actual_kwh": 2.0, "forecast_kwh": 8.0} for i in range(20)])
        f = self.make(mask=_mask(DARK), models=MODELS)
        self.assertIsNone(f._fetch_model_history(ARRAY[0], "2026-10-01", "2026-10-20"))
        got = f.fetch_forecast(force=True)
        self.assertEqual(f._model_records, [])
        self.assertEqual(got["blendModels"], [])
        self.assertEqual(got["forecastStatus"], "OK")

    def test_a_model_reply_without_the_diffuse_light_costs_the_blend_only(self):
        self._one_field_short(omf.FIELD_DHI, with_models=True)
        f = self.make(mask=_mask(DARK), models=MODELS)
        got = f.fetch_forecast(force=True)
        self.assertEqual(got["forecastStatus"], "OK")
        self.assertEqual(got["blendModels"], [])
        self.assertAlmostEqual(got["todayKwh"], self.FLOOR_DAY, places=1)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "openmeteo_models_Only.json")))
        self.assertEqual(f._model_records, [])

    # --- every fetcher places the sun by the reply's own clock ------------
    # On 30 October the sun is due south at about 11:44 UTC. A figure labelled
    # 13:00 on a UTC clock is for 12:00 to 13:00, sun in the west, unshaded by
    # the MORNING grid. The same label on a clock an hour ahead is for 11:00 to
    # 12:00, sun mostly in the east, shaded. Each fetcher is asked both ways.

    def _noon_figure(self, fetch):
        out = []
        for offset in (0, 3600):
            self.dir  = _tmpdirs.mkdtemp()
            self.stub = omf.requests = _Requests(offset=offset)
            out.append(fetch(self.make(mask=_mask(MORNING), models=MODELS)))
        return out

    def test_the_default_fetch_places_the_sun_by_the_replys_clock(self):
        def fetch(f):
            return dict((t, v) for t, v, *_ in f._fetch_array(ARRAY[0]))[f"{DAY_1}T13:00"]
        utc, ahead = self._noon_figure(fetch)
        self.assertEqual(utc, 400.0)
        self.assertLess(ahead, 100.0)

    def test_the_model_fetch_places_the_sun_by_the_replys_clock(self):
        def fetch(f):
            data = f._fetch_model_array(ARRAY[0])
            return data[UK][data["time"].index(f"{DAY_1}T13:00")]
        utc, ahead = self._noon_figure(fetch)
        self.assertEqual(utc, 400.0)
        self.assertLess(ahead, 100.0)

    def test_the_archive_fetch_places_the_sun_by_the_replys_clock(self):
        def fetch(f):
            data = f._fetch_model_history(ARRAY[0], "2026-10-20", "2026-10-29")
            return data[UK][data["time"].index("2026-10-29T13:00")]
        utc, ahead = self._noon_figure(fetch)
        self.assertEqual(utc, 400.0)
        self.assertLess(ahead, 100.0)

    def test_no_clock_is_a_failed_fetch_not_an_unshaded_one(self):
        self.stub.offset = None
        saved = omf._solar_shape.reply_offset
        omf._solar_shape.reply_offset = lambda _at: None
        try:
            f = self.make(mask=_mask(DARK))
            with self.assertRaises(ValueError):
                f._shaded(ARRAY[0], ["2026-07-01T12:00"], [400.0], [600.0], [0.0], None)
            got = f.fetch_forecast(force=True)
        finally:
            omf._solar_shape.reply_offset = saved
        self.assertNotEqual(got["forecastStatus"], "OK")
        self.assertEqual(got["todayKwh"], 0.0)


class TestCachesKeepToTheirScale(_Base):

    def test_what_a_grid_wrote_is_marked(self):
        self.make(mask=_mask(DARK), models=MODELS).fetch_forecast(force=True)
        tag = ss.SHADE_MASK_VERSION
        self.assertEqual(self._read("openmeteo_cache_Only.json")["shade"], tag)
        self.assertEqual(self._read("openmeteo_models_Only.json")["shade"], tag)
        self.assertEqual(self._read("openmeteo_combined_cache.json")["shadeMask"], tag)
        self.assertEqual(self._read("morning_baseline.json")["shade"], {DAY_1: tag})

    def test_an_open_sky_cache_is_not_served_to_a_grid(self):
        self.make().fetch_forecast(force=True)                       # writes open-sky caches
        before = len(self.stub.calls)
        f = self.make(mask=_mask(DARK))
        f._load_combined_cache()          # again, now that the clock is the test's
        self.assertIsNone(f._cached_forecast)                         # no pre-warm
        got = f.fetch_forecast()
        self.assertGreater(len(self.stub.calls), before)              # it fetched afresh
        self.assertAlmostEqual(got["todayKwh"], self.FLOOR_DAY, places=1)

    def test_a_grids_cache_is_not_served_to_an_open_sky(self):
        self.make(mask=_mask(DARK), models=MODELS).fetch_forecast(force=True)
        before = len(self.stub.calls)
        f = self.make(models=MODELS)
        f._load_combined_cache()
        self.assertIsNone(f._cached_forecast)
        got = f.fetch_forecast()
        self.assertGreater(len(self.stub.calls), before + 1)          # default and models
        self.assertAlmostEqual(got["todayKwh"], self.OPEN_DAY, places=1)
        self.assertAlmostEqual(got["modelDayKwh"][DAY_1][UK], self.OPEN_DAY, places=1)

    def test_a_cache_on_the_same_scale_is_still_served(self):
        self.make(mask=_mask(DARK)).fetch_forecast(force=True)
        before = len(self.stub.calls)
        f = self.make(mask=_mask(DARK))
        f._load_combined_cache()
        self.assertIsNotNone(f._cached_forecast)                      # pre-warmed
        f._cached_forecast = None                                     # force the array cache
        f.fetch_forecast()
        self.assertEqual(len(self.stub.calls), before)


class TestRecordsKeepToTheirScale(_Base):

    def _rows(self, days, tag=0, source="seed", start=datetime(2026, 9, 1), **forecasts):
        rows = []
        for i in range(days):
            row = {"date": (start + timedelta(days=i)).strftime("%Y-%m-%d"), "actual_kwh": 10.0,
                   "source": source, "models": dict(forecasts)}
            if tag:
                row["shade"] = tag
            rows.append(row)
        return rows

    def test_only_records_on_the_scale_in_use_are_handed_on(self):
        tag = ss.SHADE_MASK_VERSION
        rows = self._rows(3) + self._rows(2, tag=tag, start=datetime(2026, 10, 1))
        self.assertEqual(len(self.make()._on_this_scale(rows)), 3)
        self.assertEqual(len(self.make(mask=_mask(DARK))._on_this_scale(rows)), 2)
        self.assertEqual(self.make()._on_this_scale(None), [])

    def test_open_sky_records_do_not_scale_a_shaded_forecast(self):
        # Twenty days that would scale every model by 0.5, all made without a grid.
        self._write("openmeteo_model_records.json",
                    self._rows(20, **{UK: 20.0, IFS: 20.0, AIFS: 20.0}))
        got = self.make(mask=_mask(DARK), models=MODELS).fetch_forecast(force=True)
        self.assertEqual(got["blendModels"], [])                      # nothing to scale on
        self.assertAlmostEqual(got["correctedTodayKwh"], self.FLOOR_DAY, places=1)

    def test_shaded_records_do_not_scale_an_open_sky_forecast(self):
        self._write("openmeteo_model_records.json",
                    self._rows(20, tag=ss.SHADE_MASK_VERSION, **{UK: 20.0, IFS: 20.0, AIFS: 20.0}))
        got = self.make(models=MODELS).fetch_forecast(force=True)
        self.assertEqual(got["blendModels"], [])

    def test_records_on_this_scale_do(self):
        self._write("openmeteo_model_records.json",
                    self._rows(20, tag=ss.SHADE_MASK_VERSION, **{UK: 20.0, IFS: 20.0, AIFS: 20.0}))
        got = self.make(mask=_mask(DARK), models=MODELS).fetch_forecast(force=True)
        self.assertEqual(sorted(got["blendModels"]), sorted(MODELS))
        self.assertAlmostEqual(got["correctedTodayKwh"], self.FLOOR_DAY * 0.5, places=1)

    def _accuracy(self, days=20, actual=2.0):
        self._write("openmeteo_accuracy_records.json", [
            {"date": (datetime(2026, 10, 1) + timedelta(days=i)).strftime("%Y-%m-%d"),
             "actual_kwh": actual, "forecast_kwh": 8.0} for i in range(days)])

    def test_the_seed_is_shaded_marked_and_used_at_once(self):
        self._accuracy()
        f = self.make(mask=_mask(DARK), models=MODELS)
        got = f.fetch_forecast(force=True)
        self.assertEqual(len(f._model_records), 20)
        for row in f._model_records:
            self.assertEqual(row["shade"], ss.SHADE_MASK_VERSION)
            self.assertAlmostEqual(row["models"][UK], self.FLOOR_DAY, places=1)
        self.assertEqual(sorted(got["blendModels"]), sorted(MODELS))
        # 2 kWh made against the shaded figure each day: the scale is their ratio.
        self.assertAlmostEqual(got["correctedTodayKwh"], 2.0, places=1)

    def test_a_live_record_from_the_other_scale_is_moved_not_lost(self):
        self._accuracy()
        live = self._rows(20, source="live", start=datetime(2026, 10, 1),
                          **{UK: 28.0, IFS: 28.0, AIFS: 28.0})
        for row in live:
            row["actual_kwh"], row["headline_kwh"] = 2.0, 7.7
        self._write("openmeteo_model_records.json", live)
        f = self.make(mask=_mask(DARK), models=MODELS)
        f.fetch_forecast(force=True)
        self.assertEqual(len(f._model_records), 20)
        for row in f._model_records:
            self.assertEqual(row["source"], "live")
            self.assertEqual(row["headline_kwh"], 7.7)
            self.assertEqual(row["actual_kwh"], 2.0)
            self.assertEqual(row["shade"], ss.SHADE_MASK_VERSION)
            self.assertAlmostEqual(row["models"][UK], self.FLOOR_DAY, places=1)

    def test_going_back_to_an_open_sky_moves_them_back(self):
        self._accuracy()
        live = self._rows(20, tag=ss.SHADE_MASK_VERSION, source="live",
                          start=datetime(2026, 10, 1), **{UK: 1.0, IFS: 1.0, AIFS: 1.0})
        self._write("openmeteo_model_records.json", live)
        f = self.make(models=MODELS)
        f.fetch_forecast(force=True)
        for row in f._model_records:
            self.assertNotIn("shade", row)
            self.assertEqual(row["source"], "live")
            self.assertAlmostEqual(row["models"][UK], self.OPEN_DAY, places=1)

    def test_a_live_record_on_this_scale_still_outranks_the_seed(self):
        self._accuracy(days=12)
        live = self._rows(12, tag=ss.SHADE_MASK_VERSION, source="live",
                          start=datetime(2026, 10, 1), **{UK: 3.3})      # one model only
        self._write("openmeteo_model_records.json", live)
        f = self.make(mask=_mask(DARK), models=MODELS)
        f.fetch_forecast(force=True)                                    # IFS and AIFS need a seed
        self.assertEqual([r["models"] for r in f._model_records], [{UK: 3.3}] * 12)

    def test_the_evening_figure_and_its_grade_carry_the_mark(self):
        evening = datetime(2026, 10, 30, 19, 0)
        f = self.make(mask=_mask(DARK), models=MODELS, now=evening)
        f.fetch_forecast(force=True)
        self.assertEqual(self._read("openmeteo_day_ahead.json")["2026-10-31"]["shade"],
                         ss.SHADE_MASK_VERSION)
        f.record_accuracy(3.0, "2026-10-31")
        self.assertEqual(f._model_records[-1]["shade"], ss.SHADE_MASK_VERSION)
        self.assertEqual(f._model_records[-1]["source"], "live")

    def test_an_evening_figure_for_a_day_to_come_is_taken_again_on_this_scale(self):
        # The version before the grid captures tomorrow on the open-sky scale at
        # 6pm. Kept, that day would be graded open-sky and never count.
        self._write("openmeteo_day_ahead.json",
                    {"2026-10-31": {"headline_kwh": 5.0, "models": {UK: 6.0}},
                     "2026-10-30": {"headline_kwh": 4.0, "models": {UK: 5.0}}})
        evening = datetime(2026, 10, 30, 19, 0)
        f = self.make(mask=_mask(DARK), models=MODELS, now=evening)
        f.fetch_forecast(force=True)
        self.assertEqual(f._day_ahead["2026-10-30"]["headline_kwh"], 4.0)   # today's stands
        self.assertEqual(f._day_ahead["2026-10-31"]["shade"], ss.SHADE_MASK_VERSION)
        self.assertAlmostEqual(f._day_ahead["2026-10-31"]["models"][UK], self.FLOOR_DAY, places=1)

    def test_an_evening_figure_on_this_scale_is_kept(self):
        tag = ss.SHADE_MASK_VERSION
        self._write("openmeteo_day_ahead.json",
                    {"2026-10-31": {"headline_kwh": 5.0, "models": {UK: 6.0}, "shade": tag}})
        evening = datetime(2026, 10, 30, 19, 0)
        f = self.make(mask=_mask(DARK), models=MODELS, now=evening)
        f.fetch_forecast(force=True)
        self.assertEqual(f._day_ahead["2026-10-31"]["headline_kwh"], 5.0)
        open_sky = {"2026-10-31": {"headline_kwh": 5.0, "models": {UK: 6.0}}}
        self._write("openmeteo_day_ahead.json", open_sky)
        g = self.make(models=MODELS, now=evening)
        g.fetch_forecast(force=True)
        self.assertEqual(g._day_ahead, open_sky)
        # And a figure made with a grid is taken again once the grid has gone.
        self._write("openmeteo_day_ahead.json",
                    {"2026-10-31": {"headline_kwh": 5.0, "models": {UK: 6.0}, "shade": tag}})
        h = self.make(models=MODELS, now=evening)
        h.fetch_forecast(force=True)
        self.assertNotIn("shade", h._day_ahead["2026-10-31"])
        self.assertNotEqual(h._day_ahead["2026-10-31"]["headline_kwh"], 5.0)

    def test_an_evening_figure_made_before_the_grid_is_graded_as_open_sky(self):
        self._write("openmeteo_day_ahead.json",
                    {"2026-10-30": {"headline_kwh": 5.0, "models": {UK: 6.0}}})
        f = self.make(mask=_mask(DARK), models=MODELS)
        f.record_accuracy(3.0, "2026-10-30")
        self.assertNotIn("shade", f._model_records[-1])
        self.assertEqual(f._on_this_scale(f._model_records), [])


class TestBiasBandsKeepToTheirScale(_Base):

    def _records(self, tag=0, factor=0.6, days=12):
        rows = []
        for i in range(days):
            row = {"date": f"2026-10-{i + 1:02d}", "month": "2026-10", "forecast_kwh": 30.0,
                   "actual_kwh": 30.0 * factor, "factor": factor}
            if tag:
                row["shade"] = tag
            rows.append(row)
        return rows

    def test_open_sky_records_set_no_band_for_a_shaded_forecast(self):
        self._write("openmeteo_accuracy_records.json", self._records())
        f = self.make(mask=_mask(DARK))
        f.load_correction_factor()
        self.assertEqual(f._correction_factor, 1.0)
        self.assertEqual([b for _c, b in f._correction_bands], [1.0] * 5)

    # --- until three shaded days are graded, the models' scales stand in ---

    def _seeded(self, mask, models=MODELS):
        self._write("openmeteo_accuracy_records.json", [
            {"date": (datetime(2026, 10, 1) + timedelta(days=i)).strftime("%Y-%m-%d"),
             "actual_kwh": 2.0, "forecast_kwh": 8.0} for i in range(20)])
        f = self.make(mask=mask, models=models)
        f.load_correction_factor()
        return f

    def test_a_new_grid_starts_the_fallback_at_the_models_own_scale(self):
        f = self._seeded(_mask(DARK))
        self.assertEqual(f._correction_factor, 1.0)            # nothing known yet
        got = f.fetch_forecast(force=True)                     # the seed runs
        scale = 2.0 / self.FLOOR_DAY                           # made / shaded forecast
        self.assertAlmostEqual(f._correction_factor, scale, places=2)
        self.assertEqual([b for _c, b in f._correction_bands], [f._correction_factor] * 5)
        self.assertAlmostEqual(got["biasFactor"], scale, places=2)
        # A restart finds the seeded records and starts from the same place.
        again = self.make(mask=_mask(DARK), models=MODELS)
        again.load_correction_factor()
        self.assertAlmostEqual(again._correction_factor, scale, places=2)

    def test_the_stand_in_is_clamped_like_any_factor(self):
        f = self._seeded(_mask(DARK))
        f._model_records = [dict(date=f"2026-10-{d:02d}", actual_kwh=90.0, source="seed",
                                 shade=ss.SHADE_MASK_VERSION,
                                 models={m: 10.0 for m in MODELS}) for d in range(1, 21)]
        self.assertEqual(f._stand_in_factor(), omf.BIAS_CORRECTION_MAX)

    def test_no_stand_in_without_a_grid_or_without_enough_models(self):
        f = self._seeded(None)
        f.fetch_forecast(force=True)
        self.assertEqual(f._stand_in_factor(), 1.0)
        one = self._seeded(_mask(DARK), models=MODELS[:1])
        one.fetch_forecast(force=True)
        self.assertEqual(one._stand_in_factor(), 1.0)
        self.assertEqual(one._correction_factor, 1.0)

    def test_a_winter_of_small_days_still_has_the_stand_in(self):
        # The real case: days are being graded on the new scale, and none of
        # them was forecast at 10 kWh or more, so none can set a factor.
        f = self._seeded(_mask(DARK))
        f.fetch_forecast(force=True)
        scale = 2.0 / self.FLOOR_DAY
        small = [dict(row, forecast_kwh=4.0, actual_kwh=3.0)
                 for row in self._records(tag=ss.SHADE_MASK_VERSION, days=12)]
        two_big = self._records(tag=ss.SHADE_MASK_VERSION, factor=0.9, days=2)
        for rows in (small, two_big):
            self._write("openmeteo_accuracy_records.json", rows)
            f.load_correction_factor()
            self.assertAlmostEqual(f._correction_factor, scale, places=2)
            self.assertEqual([b for _c, b in f._correction_bands], [f._correction_factor] * 5)

    def test_three_graded_days_on_this_scale_take_over_from_the_stand_in(self):
        f = self._seeded(_mask(DARK))
        f.fetch_forecast(force=True)
        self._write("openmeteo_accuracy_records.json",
                    self._records(tag=ss.SHADE_MASK_VERSION, factor=0.9, days=3))
        f.load_correction_factor()
        self.assertAlmostEqual(f._correction_factor, 0.9, places=3)

    def test_they_still_set_the_bands_for_an_open_sky(self):
        self._write("openmeteo_accuracy_records.json", self._records())
        f = self.make()
        f.load_correction_factor()
        self.assertAlmostEqual(f._correction_factor, 0.6)
        self.assertAlmostEqual(dict(f._correction_bands)[30.0], 0.6)

    def test_shaded_records_set_the_bands_for_a_shaded_forecast_only(self):
        self._write("openmeteo_accuracy_records.json",
                    self._records() + self._records(tag=ss.SHADE_MASK_VERSION, factor=0.9))
        shaded = self.make(mask=_mask(DARK))
        shaded.load_correction_factor()
        self.assertAlmostEqual(dict(shaded._correction_bands)[30.0], 0.9)
        open_sky = self.make()
        open_sky.load_correction_factor()
        self.assertAlmostEqual(dict(open_sky._correction_bands)[30.0], 0.6)

    def test_the_days_record_takes_the_scale_its_baseline_was_made_on(self):
        f = self.make(mask=_mask(DARK))
        f.fetch_forecast(force=True)                     # captures the day's baseline, shaded
        f.record_accuracy(2.0, DAY_1)
        self.assertEqual(self._read("openmeteo_accuracy_records.json")[-1]["shade"],
                         ss.SHADE_MASK_VERSION)

    def test_a_baseline_made_before_the_grid_gives_an_open_sky_record(self):
        self._write("morning_baseline.json", {"baselines": {DAY_1: 28.0}})
        f = self.make(mask=_mask(DARK))
        f.fetch_forecast(force=True)                     # the baseline is already held
        f.record_accuracy(20.0, DAY_1)
        row = self._read("openmeteo_accuracy_records.json")[-1]
        self.assertNotIn("shade", row)
        self.assertEqual(row["forecast_kwh"], 28.0)

    def test_the_baselines_mark_survives_a_restart(self):
        self.make(mask=_mask(DARK)).fetch_forecast(force=True)
        f = self.make(mask=_mask(DARK))
        self.assertEqual(f._baseline_shade, {DAY_1: ss.SHADE_MASK_VERSION})
        f.record_accuracy(2.0, DAY_1)
        self.assertEqual(self._read("openmeteo_accuracy_records.json")[-1]["shade"],
                         ss.SHADE_MASK_VERSION)


if __name__ == "__main__":
    unittest.main()
