#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    solar_shade.py
# Description: What stands between the sun and each PV array, by where the sun is.
#              A grid per array, measured from this house's own per-string output,
#              says what share of the direct sun reaches the array from each patch
#              of sky. The forecast takes the blocked share of the direct beam off
#              each hour's irradiance before it is turned into kWh.
# Author:      CliveS & Claude Fable 5.2
# Date:        21-12-2026 17:51
# Version:     1.0
#
# Why this exists
# ---------------
# Open-Meteo's tilted irradiance assumes an open sky. This house's has things in
# it: in mid-December the South array is in shade before about 10am, again from
# about 1:30pm, and partly at midday, and on a clear day it gets well under half
# the direct sun the forecast assumes. One flat "shade" figure per array cannot
# say that, because the loss depends on where the sun is and on whether the sun
# is out at all: a dull day loses almost nothing.
#
# What the grid holds
# -------------------
# shade_mask.json has one grid per array. A cell is a patch of sky, 5 degrees of
# bearing by 2 degrees of height, and its value is the share of the direct beam
# that reached the array when the sun was there: 1.0 lit, 0.0 fully shaded. It is
# measured, not surveyed: tools/shade_mask.py builds it from the inverter's
# per-string power on the minutes the sun was out and the inverter was free to
# take all the panels gave (at the export limit, or on a full battery, every
# string drops together and that reads exactly like shade). So a cell also soaks up
# anything else that makes the array give less than its stated tilt and bearing
# would, such as a roof that does not face quite where the quotation says. That
# is fine, and it is why the grid is only good for the tilt and bearing it was
# built with: problems() refuses a grid whose geometry is not the forecast's.
#
# Sky the grid has not seen
# -------------------------
# The first grid was built from 13 August to 21 December 2026, so it has never
# seen the sun higher than about 44 degrees or further round than the autumn
# sunrise and sunset. transmission() answers for those patches like this:
#   - a bearing with no cells at all: 1.0, nothing known to be in the way;
#   - above the highest cell of a bearing: that highest cell;
#   - below the lowest: that lowest cell;
#   - a gap between cells: the nearest cell, the lower of two equally near.
# Carrying the top cell upward keeps a shadow that is still there at the top of
# what was seen (the South array's south-east shade at 36 degrees of sun), and
# on the day-ahead archive it beat calling everything above the grid clear (a
# mean daily error of 2.57 kWh against 2.77, 14 August to 20 December 2026). It
# is still a guess: from the end of April to mid-August the sun is higher than
# anything the first grid saw. Rebuild the grid at the end of May and again
# after midsummer. The builder itself writes cells that fade to open sky above
# a column seen only near the horizon (top cell under 20 degrees), so a hedge
# on the skyline is not carried up into a June evening.
#
# What it is good for, measured (docs/solar-shade.md has the tables)
# -------------------------------------------------------------------
# It puts the day's solar in the right hours: energy forecast in the wrong hour
# fell from 2.32 to 2.01 kWh a day over 127 days, better in every month. It
# brings the clear winter day nearer (November and December: 1.37 to 1.23 kWh
# mean error on days the grid was not built from). It does not improve the day's
# total over the whole record (2.55 without it, 2.60 on days the grid was not
# built from), and September was worse (3.96 to 4.43), because the scaling
# follows the last 45 days, was still running low from August, and a shade map
# lowers sunny days further.
#
# The sum
# -------
# For one array and one hour:
#     blocked  = mean over the hour of  max(cos(incidence), 0) x (1 - transmission)
#     shaded   = max(GTI - DNI x blocked,  min(GTI, DHI x (1 + cos(tilt)) / 2))
# GTI is the tilted irradiance, DNI the direct beam measured square-on to the sun,
# DHI the diffuse light on a flat surface. DNI x cos(incidence) is the beam as it
# lands on the array, so DNI x blocked is the part of it that never arrives. The
# floor is the diffuse light on the tilted array: shade takes the beam, not the
# sky's glow. With DNI at zero (a dull hour) nothing changes.
#
# No indigo, no network, no numpy: plain arithmetic, so the tests can run it.

import json
import math
import os
from datetime import timedelta, timezone

# Bumped when the meaning of the grid or of the sum changes, and whenever a
# rebuilt grid ships. Forecast records and caches made with a grid carry this
# number, so figures on one grid's scale are never mixed with figures on
# another's or on the open-sky scale; after a bump the plugin learns its scaling
# again from the archive.
SHADE_MASK_VERSION = 1

# The one switch. False puts the forecast back on the open-sky scale; the
# records made with the grid are then left out of the scaling, and the reverse.
APPLY_SHADE_MASK = True

MASK_FILE = "shade_mask.json"

# The sun's place is sampled at these minutes before the end of each hour.
SUB_STEPS_MIN = (55, 45, 35, 25, 15, 5)

# A sanity bound on the figures handed in (W/m2), as for GTI in the forecast.
IRRADIANCE_MAX_WM2 = 1500.0


# ============================================================
# The sun
# ============================================================

def sun_position(when_utc, latitude, longitude):
    """(height, bearing) of the sun in degrees at a UTC moment.

    Height is above the horizon, negative when the sun is down, with no
    allowance for refraction. Bearing is a compass one: 0 north, 90 east,
    180 south. NOAA's low-accuracy formulae, good to a small fraction of a
    degree, which is far finer than the grid.

    `when_utc` is a datetime; a naive one is taken as UTC.
    """
    if when_utc.tzinfo is not None:
        when_utc = when_utc.astimezone(timezone.utc).replace(tzinfo=None)
    y, m = when_utc.year, when_utc.month
    day = (when_utc.day
           + (when_utc.hour + (when_utc.minute + when_utc.second / 60.0) / 60.0) / 24.0)
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    jd = (math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1))
          + day + b - 1524.5)
    t = (jd - 2451545.0) / 36525.0

    l0 = (280.46646 + t * (36000.76983 + 0.0003032 * t)) % 360.0
    mean_anom = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    ecc = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    mr = math.radians(mean_anom)
    centre = (math.sin(mr) * (1.914602 - t * (0.004817 + 0.000014 * t))
              + math.sin(2 * mr) * (0.019993 - 0.000101 * t)
              + math.sin(3 * mr) * 0.000289)
    omega = math.radians(125.04 - 1934.136 * t)
    lam = l0 + centre - 0.00569 - 0.00478 * math.sin(omega)
    eps0 = 23.0 + (26.0 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60.0) / 60.0
    eps = eps0 + 0.00256 * math.cos(omega)
    dec = math.asin(math.sin(math.radians(eps)) * math.sin(math.radians(lam)))

    yy = math.tan(math.radians(eps / 2.0)) ** 2
    l0r = math.radians(l0)
    eq_time = 4.0 * math.degrees(
        yy * math.sin(2 * l0r) - 2 * ecc * math.sin(mr)
        + 4 * ecc * yy * math.sin(mr) * math.cos(2 * l0r)
        - 0.5 * yy * yy * math.sin(4 * l0r) - 1.25 * ecc * ecc * math.sin(2 * mr))

    minutes = when_utc.hour * 60.0 + when_utc.minute + when_utc.second / 60.0
    true_solar = (minutes + eq_time + 4.0 * float(longitude)) % 1440.0
    hour_angle = math.radians(true_solar / 4.0 - 180.0)

    lat = math.radians(float(latitude))
    cos_zen = (math.sin(lat) * math.sin(dec)
               + math.cos(lat) * math.cos(dec) * math.cos(hour_angle))
    height = 90.0 - math.degrees(math.acos(max(-1.0, min(1.0, cos_zen))))
    bearing = (math.degrees(math.atan2(
        math.sin(hour_angle),
        math.cos(hour_angle) * math.sin(lat) - math.tan(dec) * math.cos(lat))) + 180.0) % 360.0
    return height, bearing


def panel_bearing(openmeteo_azimuth):
    """Compass bearing an array faces, from Open-Meteo's azimuth (0 south, 90 west)."""
    return (180.0 + float(openmeteo_azimuth)) % 360.0


def cos_incidence(height, bearing, tilt, faces):
    """Cosine of the angle between the sun and the array's face.

    1.0 with the sun square-on, 0 edge-on, negative with the sun behind it.
    `faces` is the compass bearing the array faces; `tilt` is from horizontal.
    """
    zen = math.radians(90.0 - height)
    tlt = math.radians(float(tilt))
    return (math.cos(zen) * math.cos(tlt)
            + math.sin(zen) * math.sin(tlt) * math.cos(math.radians(bearing - faces)))


# ============================================================
# The grid
# ============================================================

class ShadeMask:
    """The grids for every array, as read from shade_mask.json."""

    def __init__(self, data):
        """Build from the file's contents. Raises ValueError on anything malformed."""
        if not isinstance(data, dict):
            raise ValueError("not an object")
        self.version = int(data.get("version", 0))
        if self.version != SHADE_MASK_VERSION:
            raise ValueError(f"version {self.version}, this code reads {SHADE_MASK_VERSION}")
        self.az_step = int(data.get("az_step", 0))
        self.el_step = int(data.get("el_step", 0))
        if self.az_step <= 0 or self.el_step <= 0:
            raise ValueError("bad step sizes")
        self.built     = str(data.get("built", ""))
        self.data_from = str(data.get("data_from", ""))
        self.data_to   = str(data.get("data_to", ""))
        arrays = data.get("arrays")
        if not isinstance(arrays, dict) or not arrays:
            raise ValueError("no arrays")
        self.arrays = {}
        for name, entry in arrays.items():
            grid = {}
            for az_key, column in (entry.get("cells") or {}).items():
                col = {}
                for el_key, value in column.items():
                    value = float(value)
                    if not (0.0 <= value <= 1.0):     # also refuses NaN
                        raise ValueError(f"{name}: cell {az_key},{el_key} is {value}")
                    col[int(el_key)] = value
                if col:
                    grid[int(az_key)] = (sorted(col), col)
            self.arrays[str(name)] = {
                "tilt":    float(entry.get("tilt")),
                "azimuth": float(entry.get("azimuth")),
                "grid":    grid,
            }

    def problems(self, arrays):
        """Why this grid cannot serve these arrays, as a list of sentences.

        Empty means it can. The grid is only right for the tilt and bearing it
        was measured against, and for every array at once: one array shaded
        and three not would be a forecast on two scales.
        """
        out = []
        for cfg in arrays:
            held = self.arrays.get(str(cfg.get("name")))
            if held is None:
                out.append(f"it has no grid for the {cfg.get('name')} array")
                continue
            try:
                same = (abs(float(cfg["tilt"]) - held["tilt"]) < 0.01
                        and abs(float(cfg["azimuth"]) - held["azimuth"]) < 0.01)
            except (KeyError, TypeError, ValueError):
                same = False
            if not same:
                out.append(
                    f"the {cfg.get('name')} array is set to tilt {cfg.get('tilt')} and "
                    f"azimuth {cfg.get('azimuth')}, and its grid was measured at tilt "
                    f"{held['tilt']:g} and azimuth {held['azimuth']:g}")
        return out

    def transmission(self, array_name, bearing, height):
        """Share of the direct beam that reaches the array with the sun there.

        1.0 for an array or a bearing the grid knows nothing about. See the
        header for how a patch the grid has not seen is answered.
        """
        held = self.arrays.get(array_name)
        if held is None:
            return 1.0
        az_bin = int(math.floor((bearing % 360.0) / self.az_step) * self.az_step)
        column = held["grid"].get(az_bin)
        if column is None:
            return 1.0
        heights, cells = column
        el_bin = int(math.floor(height / self.el_step) * self.el_step)
        if el_bin in cells:
            return cells[el_bin]
        if el_bin < heights[0]:
            return cells[heights[0]]
        if el_bin > heights[-1]:
            return cells[heights[-1]]
        return cells[min(heights, key=lambda h: abs(h - el_bin))]

    def blocked(self, array_cfg, hour_end_utc, latitude, longitude):
        """The share of an hour's direct beam (as DNI) that shade keeps off the array.

        The mean, over the hour ending at `hour_end_utc`, of
        max(cos(incidence), 0) x (1 - transmission). Zero with the sun down,
        behind the array, or in open sky.
        """
        name  = str(array_cfg.get("name"))
        tilt  = float(array_cfg["tilt"])
        faces = panel_bearing(array_cfg["azimuth"])
        total = 0.0
        for minutes in SUB_STEPS_MIN:
            height, bearing = sun_position(
                hour_end_utc - timedelta(minutes=minutes), latitude, longitude)
            if height <= 0.0:
                continue
            cos_inc = cos_incidence(height, bearing, tilt, faces)
            if cos_inc <= 0.0:
                continue
            total += cos_inc * (1.0 - self.transmission(name, bearing, height))
        return total / len(SUB_STEPS_MIN)


def shaded_irradiance(gti, dni, dhi, blocked, tilt):
    """An hour's tilted irradiance with the blocked share of the beam taken off.

    None stays None. With no direct or diffuse figure for the hour, or nothing
    blocked, the figure comes back as it went in.
    """
    if gti is None:
        return None
    gti = min(max(float(gti), 0.0), IRRADIANCE_MAX_WM2)
    if dni is None or dhi is None or blocked <= 0.0:
        return gti
    try:
        dni = min(max(float(dni), 0.0), IRRADIANCE_MAX_WM2)
        dhi = min(max(float(dhi), 0.0), IRRADIANCE_MAX_WM2)
    except (TypeError, ValueError):
        return gti
    if dni != dni or dhi != dhi:                      # NaN
        return gti
    floor = min(gti, dhi * (1.0 + math.cos(math.radians(float(tilt)))) / 2.0)
    return max(gti - dni * blocked, floor)


def load_mask(path=None):
    """(ShadeMask, None) from the grid file, or (None, why not).

    `path` defaults to shade_mask.json beside this module. A missing or broken
    file is not an error to raise: the forecast runs on the open-sky scale and
    says so once.
    """
    if path is None:
        try:
            here = os.path.dirname(os.path.abspath(__file__))
        except NameError:                 # a host that runs this without a file name
            here = os.getcwd()            # the plugin's cwd is "Server Plugin"
        path = os.path.join(here, MASK_FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            return ShadeMask(json.load(handle)), None
    except FileNotFoundError:
        return None, "the grid file is missing"
    except Exception as exc:              # noqa: BLE001
        # Anything at all: a damaged file (a number too long for a float, an
        # "Infinity" step, brackets nested past the parser's depth) must cost the
        # shade and not the plugin's start.
        return None, f"the grid file cannot be read ({type(exc).__name__}: {str(exc)[:120]})"


def hour_end_utc(label_naive, utc_offset):
    """The UTC moment an Open-Meteo hour label marks, or None.

    `label_naive` is the label as a naive datetime in the reply's own clock, and
    `utc_offset` that clock's offset from UTC as a timedelta.
    """
    if label_naive is None or utc_offset is None:
        return None
    try:
        return label_naive - utc_offset
    except (OverflowError, TypeError):
        return None
