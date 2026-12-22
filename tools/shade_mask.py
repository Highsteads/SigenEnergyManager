#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    shade_mask.py
# Description: Build the shade grid the solar forecast uses (shade_mask.json) from
#              the inverter's per-string history, and test a grid against the
#              archive of day-ahead forecasts before it is shipped.
# Author:      CliveS & Claude Fable 5.2
# Date:        22-12-2026 01:10
# Version:     1.5
#
# 1.5: a minute on a listed clear day when all four strings together give far less than
# the clear sky alone would is left out, because the panels are switched off. An export at
# night can start before sunset in spring, and it switches them off. At high sun a cell
# that two arrays both read as less than lit goes, where 1.4 kept one at 0.71 and 0.76 on
# the word of seven cloudy August noons. And --season: a cell can be measured from the leafy
# months or from the bare ones and not from both, in case a tree is in the way. The solar
# total of April 2026 hinted at one (docs/solar-shade.md), not surely.
#
# 1.4: two rules threw good minutes away. A sale from the battery at the export
# limit (4pm to 7pm on Flux) was counted as the inverter holding the panels back,
# though the battery is only topping up what the sun gives, so the West array's
# late sky was never measured. And one impossible reading dropped its whole day;
# now it drops the minutes round it.
#
# 1.3: the backtest scales each model with the plugin's own function
# (forecast_blend.calibration_factor), so it tests what runs, and report() gives
# the lean by how bright the FORECAST put the day. 5.153.0's notes took the
# sunniest days by what they made, and those are short of any forecast.
#
# A developer's tool. It needs numpy and pandas, which the plugin does not, and
# it is never loaded by the plugin. It reads; it writes only the files named on
# its command line.
#
#   rank      list the clearest days in the history, to choose --clear-days from
#   build     measure the grid and write it
#   fetch     save the archive of day-ahead forecasts (Open-Meteo, one call an array)
#   backtest  score the forecast with and without a grid against what was generated
#
# Typical run, from the repo root, with the framework Python that has pandas:
#   PY=/Library/Frameworks/Python.framework/Versions/3.13/bin/python3
#   $PY tools/shade_mask.py rank  --db <indigo_history.sqlite> --device <id> --lat <lat> --lon <lon>
#   $PY tools/shade_mask.py build --db ... --device ... --lat ... --lon ... --export-cap-w 4000 \
#         --clear-days 2026-08-24,2026-09-13,... --out /scratch/shade_mask.json
#   $PY tools/shade_mask.py build ... --season leaf --out /scratch/mask_in_leaf.json
#   $PY tools/shade_mask.py build ... --parity odd  --out /scratch/mask_odd.json
#   $PY tools/shade_mask.py build ... --parity even --out /scratch/mask_even.json
#   $PY tools/shade_mask.py fetch --lat ... --lon ... --start 2026-06-25 --end 2026-12-20 \
#         --out /scratch/archive.json
#   $PY tools/shade_mask.py backtest --archive /scratch/archive.json \
#         --history <copy of daily_history.json> --lat ... --lon ... \
#         --mask /scratch/shade_mask.json --odd /scratch/mask_odd.json --even /scratch/mask_even.json
# Judge a grid on the odd/even split as well as the whole record (a grid built
# from odd days, scored on even days, and the reverse): that is the check that it
# has measured the house and not the weather. A grid that is not the first one
# ships with solar_shade.SHADE_MASK_VERSION raised by one. docs/solar-shade.md
# has what the first grid scored, and why the day's total is not the whole test.
#
# THE DATABASE. --db is SQL Logger's SQLite file. It is opened read-only and read
# in id ranges with a pause between them, because one long read of that file
# stalls the server. Its timestamps are UTC (checked against sunrise and sunset,
# August to November 2026). The latitude and longitude are never written to the
# grid or printed.
#
# HOW A CELL IS MEASURED. On a minute when the sun is out, a string's power per
# kWp, less the diffuse light, over what a clear-sky beam would give it at that
# angle, is the share of the beam that got through. "The sun is out" means the
# day is one of --clear-days, or some string that faces the sun (cosine of the
# angle over 0.4) is plainly lit that minute. A string seen at a glancing angle
# cannot vouch for the sun: its share is a small number over a small number, and
# bright cloud passes for sunshine. A cell is the median over its minutes, and
# needs 8 of them from 2 different days.
#
# MINUTES THE INVERTER HELD THE PANELS BACK ARE LEFT OUT. At the export limit
# (--export-cap-w), or on a full battery that has stopped charging, the inverter
# turns solar away, every string drops together, and to this sum that looks
# exactly like shade. It happens on the clearest days at the highest sun, which
# is where a grid has least other evidence. Version 1.0 of this tool did not
# leave them out and measured "half the beam blocked" at midday in August and
# September; that grid was never shipped. The rule is the plugin's own
# (_pv_unclipped), a little stricter (85% of the limit, and three minutes either
# side of a held minute).
#
# MINUTES WITH THE PANELS SWITCHED OFF. Two of the inverter's modes do that, whatever
# the sun: charging from the grid first, and selling from the battery first. Every
# string then reads a few watts. Only a listed clear day could let such a minute in, as
# no string is lit to vouch for the sun, and there it is known by being darker than the
# clear sky's own light would leave a roof in full shade (DARK_SHARE).
#
# ONE MORE CHECK ON THE HIGH SUN. Where two arrays that face more than 60 degrees
# apart both read a patch of sky at 34 degrees or higher as less than lit, the cell is
# left out of both. A shadow that tall falling on two different roof faces at
# once is far less likely than a held-back minute or thin cloud that the rules
# above missed, and a wrong cell at the top of a column is carried upward for
# the whole summer.
# Each array's lit cells are then scaled to 1.0, and anything within 15% of lit
# is called lit, so the grid describes shade and leaves the size of the forecast
# to the plugin's own scaling.

import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "SigenEnergyManager.indigoPlugin",
                                "Contents", "Server Plugin"))

import solar_shade                                   # noqa: E402
from forecast_blend import (                         # noqa: E402
    BLEND_MODELS, MIN_BLEND_MODELS, calibration_factor,
)
from openmeteo_forecast import ARRAYS, INVERTER_CAP_KW, PERFORMANCE_RATIO  # noqa: E402

# Which inverter string feeds which array. The plugin's pvStringLabels pref says
# "West, East, South, Garage" for strings 1 to 4; the Garage string is the
# array the forecast calls NorthEast.
STRINGS = {"West": "pv1", "East": "pv2", "South": "pv3", "NorthEast": "pv4"}

AZ_STEP, EL_STEP = 5, 2
MIN_CELL_MINUTES, MIN_CELL_DAYS = 8, 2
LIT_MIN_COS = 0.4             # a string must face the sun this squarely to vouch for it
HELD_EXPORT_SHARE = 0.85      # of the export limit: at or above this the inverter may be turning solar away
HELD_FULL_SOC, HELD_FULL_CHARGE_W = 99.0, 100.0   # a full battery that has stopped charging
HELD_GIVING_W = 200.0         # a battery giving more than this is making up for sun that is not there
HELD_MARGIN_MIN = 3           # minutes either side of a held minute that go with it
# When the inverter had the panels switched off with the sun up (UTC, from the event
# log): in its modes "ESS first" (0x06) and "grid first" (0x03), and once in "PV first"
# with the battery's charging held at 200 W (25 October). Known to 21-12-2026; later ones
# are added by whoever reads the log. measure() does not lean on this list.
PANELS_CUT = (("2026-09-03 17:00", "2026-09-03 18:03"), ("2026-09-05 18:27", "2026-09-05 19:33"),
              ("2026-09-07 16:59", "2026-09-07 18:00"), ("2026-09-10 18:00", "2026-09-10 19:01"),
              ("2026-09-11 18:02", "2026-09-11 19:01"), ("2026-09-26 10:23", "2026-09-26 11:08"),
              ("2026-09-27 11:59", "2026-09-27 14:01"), ("2026-10-25 14:00", "2026-10-25 15:01"))
DARK_SHARE = 0.33             # of the light a clear sky gives without the sun: under this the panels are off
GLITCH_TIMES = 2.0            # a string reading this many times its rating is a bad reading
GLITCH_MARGIN_MIN = 5         # and the minutes either side go with it
LIT_SHARE = 0.85              # a cell this near to fully lit is called lit
# Two arrays that face more than COMMON_APART_DEG apart, neither lit from the same
# patch of high sky, is the inverter or thin cloud and not a shadow. Such a cell is
# left out of both grids (it becomes sky not seen).
COMMON_MIN_EL, COMMON_LOW, COMMON_APART_DEG = 34, LIT_SHARE, 60
VOUCH_FOR_SELF = True         # see measure()
LOWEST_SUN = 3.0              # degrees: under this the beam is worth nothing, and shade cannot be told from "off"
IN_LEAF = ("05-10", "10-31")  # month and day, both included: the trees round the house are in leaf
THIN_TOP_EL = 20              # a column whose highest measured cell is below this is "thin"
THIN_FADE_DEG = 10            # and its shade fades to open sky over this many degrees above it
SOLAR_CONSTANT = 1353.0
ARCHIVE_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
ARCHIVE_FIELDS = ("global_tilted_irradiance", "direct_normal_irradiance", "diffuse_radiation")


# ============================================================
# Reading the history
# ============================================================

def read_strings(db_path, device_id):
    """Per-string watts by minute (UTC index), read-only, in id ranges, with the
    battery level, battery power and grid power beside them (soc, batt, grid)."""
    table = f"device_history_{int(device_id)}"
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        lo = con.execute(f"SELECT id FROM {table} ORDER BY id ASC LIMIT 1").fetchone()[0]
        hi = con.execute(f"SELECT id FROM {table} ORDER BY id DESC LIMIT 1").fetchone()[0]
        rows, state, at = [], [], lo
        while at <= hi:
            got = con.execute(
                f"SELECT ts, pv1watts, pv2watts, pv3watts, pv4watts, batterysoc, "
                f"batterypowerwatts, gridpowerwatts FROM {table} "
                f"WHERE id >= ? AND id < ?", (at, at + 100000)).fetchall()
            rows += [r[:5] for r in got if any(v is not None for v in r[1:5])]
            state += [(r[0],) + r[5:] for r in got if any(v is not None for v in r[5:])]
            at += 100000
            time.sleep(0.05)
    finally:
        con.close()
    d = pd.DataFrame(rows, columns=["ts", "pv1", "pv2", "pv3", "pv4"])
    d["ts"] = pd.to_datetime(d["ts"])
    d = d.set_index("ts").sort_index().astype(float)
    d = d[~d.index.duplicated(keep="last")]
    d = d.resample("1min").last().ffill(limit=5).dropna()
    # SQL Logger writes a state only when it changes, so the last value stands.
    st = pd.DataFrame(state, columns=["ts", "soc", "batt", "grid"])
    st["ts"] = pd.to_datetime(st["ts"])
    st = st.set_index("ts").sort_index().astype(float)
    st = st[~st.index.duplicated(keep="last")].resample("1min").last().ffill()
    return d.join(st, how="left")


def widen(flags, minutes):
    """The flagged minutes with this many either side, on the same index."""
    every = pd.date_range(flags.index.min(), flags.index.max(), freq="1min")
    wide = (flags.reindex(every, fill_value=False)
            .rolling(2 * minutes + 1, center=True, min_periods=1).max().astype(bool))
    return wide.reindex(flags.index)


def held_now(d, export_cap_w, full_battery=True):
    """True for each minute the inverter may have been turning solar away: export at
    its limit, or a full battery taking nothing. Not while the battery gives power:
    then the inverter wants more than the sun has, and takes all of it. The one
    exception is PANELS_CUT. Needs the soc, batt and grid columns.

    A full battery with export under the limit turns nothing away: on every such minute
    up to 21-12-2026 the sun was feeding the house and the grid. The grid is built
    without those minutes all the same, to be on the safe side. full_battery=False
    counts only sun that was really lost, which is what a forecast is judged by."""
    held = (d.soc >= HELD_FULL_SOC) & (d.batt <= HELD_FULL_CHARGE_W) & full_battery
    if export_cap_w and export_cap_w > 0:
        held |= (-d.grid).clip(lower=0) >= HELD_EXPORT_SHARE * export_cap_w
    held &= ~(d.batt < -HELD_GIVING_W)
    for start, end in PANELS_CUT:
        held |= (d.index >= pd.Timestamp(start)) & (d.index <= pd.Timestamp(end))
    return held


def held_back(d, export_cap_w, full_battery=True):
    """held_now, with the minutes either side."""
    return widen(held_now(d, export_cap_w, full_battery), HELD_MARGIN_MIN)


def with_sun(d, lat, lon):
    """Add the sun's height and bearing to each minute, and keep the daylight."""
    pos = [solar_shade.sun_position(ts.to_pydatetime(), lat, lon) for ts in d.index]
    d = d.copy()
    d["el"] = [p[0] for p in pos]
    d["az"] = [p[1] for p in pos]
    return d[d.el > 0.5]


def clear_sky(el):
    """(beam square-on to the sun, diffuse on the flat) for a clear sky, W/m2."""
    s = np.sin(np.radians(el))
    air_mass = 1.0 / (s + 0.50572 * (el + 6.07995) ** -1.6364)
    dni = SOLAR_CONSTANT * 0.7 ** (air_mass ** 0.678)
    dhi = ((0.271 * SOLAR_CONSTANT - 0.294 * dni) * s).clip(lower=0)
    return dni, dhi


def cos_series(d, cfg):
    faces = solar_shade.panel_bearing(cfg["azimuth"])
    zen, tilt = np.radians(90 - d.el.values), np.radians(cfg["tilt"])
    cos = (np.cos(zen) * np.cos(tilt)
           + np.sin(zen) * np.sin(tilt) * np.cos(np.radians(d.az.values - faces)))
    return pd.Series(np.clip(cos, 0, None), index=d.index)


def drop_glitches(d):
    """Leave out the minutes round any reading far above what a string's panels can
    give (eleven days of August and September 2026 have some, up to 220 kW)."""
    bad = pd.Series(False, index=d.index)
    for cfg in ARRAYS:
        bad |= d[STRINGS[cfg["name"]]] > cfg["kwp"] * 1000 * GLITCH_TIMES
    return d[~widen(bad, GLITCH_MARGIN_MIN)] if len(d) else d


# ============================================================
# rank
# ============================================================

def cmd_rank(args):
    d = drop_glitches(with_sun(read_strings(args.db, args.device), args.lat, args.lon))
    dni, _ = clear_sky(d.el)
    total = sum(d[col] for col in STRINGS.values())
    model = sum(dni * cos_series(d, cfg) * cfg["kwp"] for cfg in ARRAYS)
    rows = []
    for day in np.unique(d.index.date):
        pick = (d.index.date == day) & (d.el.values > 8)
        if pick.sum() < 120:
            continue
        t = total[pick]
        ratio = t.sum() / model[pick].sum()
        jitter = (t.diff().abs() / t.clip(lower=200)).median()
        rows.append((day, round(ratio, 2), round(jitter, 3), round(ratio / (jitter + 0.01), 1)))
    out = pd.DataFrame(rows, columns=["day", "output/clear-sky", "jitter", "score"])
    print("Clearest days first. A clear day is smooth (low jitter) with a high ratio;")
    print("a smooth day with a low ratio and even strings is bright cloud, not clear sky.")
    print(out.sort_values("score", ascending=False).head(args.top).to_string(index=False))


# ============================================================
# build
# ============================================================

def in_leaf(days):
    """True for each day (or minute) that falls while the trees are in leaf."""
    when = pd.DatetimeIndex(days).strftime("%m-%d")
    return np.asarray((when >= IN_LEAF[0]) & (when <= IN_LEAF[1]))


def cells_seen(x):
    """The median share of the beam in each cell with enough minutes on enough days."""
    g = x.groupby(["a", "e"]).agg(med=("t", "median"), n=("t", "count"), days=("day", "nunique"))
    g = g[(g.n >= MIN_CELL_MINUTES) & (g.days >= MIN_CELL_DAYS)]
    return {(int(a), int(e)): min(1.0, float(v)) for (a, e), v in g["med"].items()}


def measure(d, clear_days, parity=None, season=None):
    """{array name: {bearing bin: {height bin: share of the beam}}} from minute data.

    season "leaf" or "bare": a cell that season saw for itself is measured from its own
    minutes, and only what it did not see is filled in from the whole record."""
    d = drop_glitches(d)
    if parity == "odd":
        d = d[d.index.dayofyear % 2 == 1]
    elif parity == "even":
        d = d[d.index.dayofyear % 2 == 0]
    dni, dhi = clear_sky(d.el)
    names = [cfg["name"] for cfg in ARRAYS]
    cfgs = {cfg["name"]: cfg for cfg in ARRAYS}
    per_kwp = {n: d[STRINGS[n]] / cfgs[n]["kwp"] for n in names}
    cos = {n: cos_series(d, cfgs[n]) for n in names}
    dif = {n: dhi * (1 + np.cos(np.radians(cfgs[n]["tilt"]))) / 2 for n in names}
    plane = {n: dni * cos[n] + dif[n] for n in names}

    # What a fully lit string gives per W/m2, from high sun.
    south_ok = (d.el > 25) & (cos["South"] > 0.4)
    k_default = float((per_kwp["South"] / plane["South"])[south_ok].quantile(0.90))
    k = {}
    for n in names:
        ok = (d.el > 25) & (cos[n] > 0.3)
        k[n] = float((per_kwp[n] / plane[n])[ok].quantile(0.90)) if ok.sum() > 500 else k_default

    # The darkest string of the four is near enough the diffuse light alone,
    # capped at a clear sky's diffuse so a lit string is never mistaken for it.
    darkest = pd.concat([per_kwp[n] / k[n] for n in names], axis=1).min(axis=1)
    share = {}
    for n in names:
        diffuse = np.minimum(darkest, dif[n])
        share[n] = (((per_kwp[n] / k[n] - diffuse) / (dni * cos[n]))
                    .where(cos[n] > 0.10).clip(lower=0, upper=1.15))
    # "The sun is out": the day is a listed clear one, or a string that faces
    # the sun squarely reads lit. With VOUCH_FOR_SELF an array's own string
    # counts as that witness. In principle that leans its partly shaded cells
    # towards lit, because it is then sampled in the minutes it was lit. It was
    # measured on 21-12-2026 over 13-Aug to 21-Dec: with the array's own word
    # left out, the cells both grids hold moved by 0.005 (South) and 0.009
    # (East) on average, 160 cells lost their only witness (East 86, West 40),
    # and the backtest's hour error went from 2.01 to 2.04 kWh a day. So the
    # lean is too small to see and the lost cells are not; it stays on.
    listed = np.isin(d.index.date, list(clear_days))
    # Four strings that together give far less than the clear sky alone are not in shade:
    # the panels are switched off. (In autumn 2026 a cut roof gave at most 0.30 of it with
    # the sun over LOWEST_SUN, and a clear day never less than 0.35. Lower than that the
    # two run together, which is one reason the sky under LOWEST_SUN is not measured.)
    sky_alone = sum(dif[n] * k[n] * cfgs[n]["kwp"] for n in names)
    listed = listed & (d[[STRINGS[n] for n in names]].sum(axis=1) >= DARK_SHARE * sky_alone).values
    vouch = {n: share[n].where(cos[n] > LIT_MIN_COS) for n in names}

    grids = {}
    for n in names:
        by = [vouch[m] for m in names if VOUCH_FOR_SELF or m != n]
        sun_out = (pd.concat(by, axis=1).max(axis=1) >= 0.75) | listed
        x = pd.DataFrame({"t": share[n], "az": d.az, "el": d.el, "day": d.index.date})
        x = x[sun_out & share[n].notna() & (d.el >= LOWEST_SUN)]
        x["a"] = (x.az // AZ_STEP * AZ_STEP).astype(int)
        x["e"] = (x.el // EL_STEP * EL_STEP).astype(int)
        cells = cells_seen(x)
        if season:
            cells.update(cells_seen(x[in_leaf(x.index) == (season == "leaf")]))
        lit_cells = [v for v in cells.values() if v >= 0.7]
        scale = float(np.median(lit_cells)) if lit_cells else 1.0
        grid = {}
        for (a, e), v in sorted(cells.items()):
            v = min(1.0, v / scale)
            grid.setdefault(str(a), {})[str(e)] = 1.0 if v >= LIT_SHARE else round(v, 2)
        grids[n] = grid
    return fade_thin_columns(drop_common_mode(grids, cfgs)), d


def drop_common_mode(grids, cfgs):
    """Take out the cells that two differently facing arrays both read as less than
    lit at high sun. Returns the grids; columns left empty are removed."""
    doomed = set()
    names = list(grids)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            apart = abs(solar_shade.panel_bearing(cfgs[a]["azimuth"])
                        - solar_shade.panel_bearing(cfgs[b]["azimuth"])) % 360
            if min(apart, 360 - apart) < COMMON_APART_DEG:
                continue
            for az, col in grids[a].items():
                for el, value in col.items():
                    other = grids[b].get(az, {}).get(el)
                    if (int(el) >= COMMON_MIN_EL and other is not None
                            and value < COMMON_LOW and other < COMMON_LOW):
                        doomed.update({(a, az, el), (b, az, el)})
    for name, az, el in doomed:
        del grids[name][az][el]
        if not grids[name][az]:
            del grids[name][az]
    return grids


def fade_thin_columns(grids):
    """Stop a column that was only ever seen near the horizon shading the sky
    far above it.

    solar_shade carries a column's highest cell upward, which is right for a
    column measured to a good height: whatever shades the sun at 40 degrees is
    most likely tall. It is wrong for a column at the edge of the bearings seen
    so far, where the sun was only ever caught setting or rising: the West
    array's column at bearing 280 topped out at 4 degrees with 0.16 of the beam
    getting through, and carried up it would have taken five sixths of the
    beam off every June evening, on the word of a hedge on the skyline. So a
    column whose top cell is below THIN_TOP_EL and shaded gets cells written
    above it that rise to open sky over THIN_FADE_DEG, which is the same answer
    an unseen bearing gets. Columns measured higher are left to carry up: on
    21-12-2026 a grid learnt from October on and judged on August and September
    put the hours better with a fade (4.46 to 4.15 kWh a day in August) and the
    day totals worse (4.66 to 5.00), so there is no case to change those.
    """
    steps = max(1, int(round(THIN_FADE_DEG / EL_STEP)))
    for grid in grids.values():
        for col in grid.values():
            top = max(int(e) for e in col)
            share = col[str(top)]
            if top >= THIN_TOP_EL or share >= 1.0:
                continue
            for k in range(1, steps + 1):
                col[str(top + EL_STEP * k)] = (
                    1.0 if k == steps else round(share + (1.0 - share) * k / steps, 2))
    return grids


def show(grids, name):
    grid = grids[name]
    bearings = sorted(int(a) for a in grid)
    if not bearings:
        return
    top = max(int(e) for col in grid.values() for e in col)
    print(f"\n{name}: tenths of the beam that gets through, by sun bearing (across) "
          f"and height (down). A dot is sky not seen.")
    print("  ht " + "".join(f"{a:>4}" for a in range(bearings[0], bearings[-1] + 1, AZ_STEP)))
    for e in range(top, -1, -EL_STEP):
        cells = (grid.get(str(a), {}).get(str(e)) for a in range(bearings[0], bearings[-1] + 1,
                                                                AZ_STEP))
        print(f"{e:>4} " + "".join("   ." if v is None else f"{int(round(v * 10)):>4}"
                                   for v in cells))


def cmd_build(args):
    clear_days = {datetime.strptime(x, "%Y-%m-%d").date()
                  for x in (args.clear_days or "").split(",") if x}
    d = with_sun(read_strings(args.db, args.device), args.lat, args.lon)
    held = held_back(d, args.export_cap_w)
    print(f"{int(held.sum())} of {len(d)} daylight minutes left out: the inverter was at its "
          f"export limit or the battery was full ({held.mean():.0%})")
    grids, used = measure(d[~held], clear_days, args.parity, getattr(args, "season", None))
    out = {
        "version":   solar_shade.SHADE_MASK_VERSION,
        "built":     datetime.now().strftime("%Y-%m-%d"),
        "data_from": str(used.index.min().date()),
        "data_to":   str(used.index.max().date()),
        "clear_days": sorted(str(x) for x in clear_days),
        "az_step":   AZ_STEP,
        "el_step":   EL_STEP,
        "arrays":    {cfg["name"]: {"tilt": cfg["tilt"], "azimuth": cfg["azimuth"],
                                    "cells": grids[cfg["name"]]} for cfg in ARRAYS},
    }
    solar_shade.ShadeMask(out)                       # refuse to write what cannot be read
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write("{\n")
        head = {k: v for k, v in out.items() if k != "arrays"}
        fh.write("".join(f" {json.dumps(k)}: {json.dumps(v)},\n" for k, v in head.items()))
        fh.write(' "arrays": {\n')
        parts = []
        for name, entry in out["arrays"].items():
            rows = ",\n".join(f"    {json.dumps(a)}: {json.dumps(col, separators=(',', ':'))}"
                              for a, col in entry["cells"].items())
            parts.append(f'  {json.dumps(name)}: {{"tilt": {json.dumps(entry["tilt"])}, '
                         f'"azimuth": {json.dumps(entry["azimuth"])}, "cells": {{\n{rows}\n  }}}}')
        fh.write(",\n".join(parts) + "\n }\n}\n")
    for cfg in ARRAYS:
        cells = [v for col in grids[cfg["name"]].values() for v in col.values()]
        print(f"{cfg['name']}: {len(cells)} cells, {sum(1 for v in cells if v < 1)} shaded")
        if args.show:
            show(grids, cfg["name"])
    print(f"written {args.out} from {out['data_from']} to {out['data_to']}"
          + (f" ({args.parity} days only)" if args.parity else "")
          + (f" (the {args.season} months first)" if getattr(args, "season", None) else ""))


# ============================================================
# fetch
# ============================================================

def cmd_fetch(args):
    out = {}
    fields = ",".join(f"{f}_previous_day1" for f in ARCHIVE_FIELDS)
    for cfg in ARRAYS:
        params = {"latitude": args.lat, "longitude": args.lon, "hourly": fields,
                  "tilt": cfg["tilt"], "azimuth": cfg["azimuth"], "timezone": "Europe/London",
                  "start_date": args.start, "end_date": args.end,
                  "models": ",".join(BLEND_MODELS)}
        with urllib.request.urlopen(ARCHIVE_URL + "?" + urllib.parse.urlencode(params),
                                    timeout=60) as reply:
            data = json.load(reply)
        out[cfg["name"]] = data["hourly"]
        out["_offset"] = data.get("utc_offset_seconds")
        print(f"{cfg['name']}: {len(data['hourly']['time'])} hours")
        time.sleep(1)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh)


# ============================================================
# backtest
# ============================================================

def model_hours(archive, mask, lat, lon):
    """{model: Series of kWh by the UTC start of each hour} for the whole house."""
    offset = pd.Timedelta(seconds=int(archive.get("_offset") or 0))
    ends = pd.to_datetime(archive[ARRAYS[0]["name"]]["time"]) - offset     # hour END, UTC
    out = {}
    for model in BLEND_MODELS:
        total = np.zeros(len(ends))
        gap = np.zeros(len(ends), bool)
        for cfg in ARRAYS:
            series = archive[cfg["name"]]
            col = lambda field: series[f"{field}_previous_day1_{model}"]          # noqa: E731
            gti, dni, dhi = (col(f) for f in ARCHIVE_FIELDS)
            scale = cfg["kwp"] * PERFORMANCE_RATIO * cfg["shade"]
            for i, end in enumerate(ends):
                value = gti[i]
                if value is None:
                    gap[i] = True
                    continue
                value = min(max(float(value), 0.0), solar_shade.IRRADIANCE_MAX_WM2)
                if mask is not None and value > 0:
                    blocked = mask.blocked(cfg, end.to_pydatetime(), lat, lon)
                    value = solar_shade.shaded_irradiance(value, dni[i], dhi[i], blocked,
                                                          cfg["tilt"])
                total[i] += value / 1000.0 * scale
        total = np.minimum(total, INVERTER_CAP_KW)
        total[gap] = np.nan
        out[model] = pd.Series(total, index=ends - pd.Timedelta(hours=1))
    return out


def day_totals(hours):
    return pd.DataFrame({m: s.groupby(s.index.date).sum(min_count=23)
                         for m, s in hours.items()})


def blended(daily, actual):
    """The day-ahead figure the plugin would have given: each model scaled on its
    own record of the days before, the scaled models averaged. Earlier days only,
    as it runs, and through the plugin's own function."""
    days = [d for d in daily.index if d in actual]
    rows = [{"date": str(d), "actual_kwh": actual[d],
             "models": {m: float(daily.at[d, m]) for m in BLEND_MODELS
                        if not np.isnan(daily.at[d, m])}} for d in days]
    out = {}
    for i, day in enumerate(days):
        figures = []
        for model in BLEND_MODELS:
            kwh = daily.at[day, model]
            if np.isnan(kwh):
                continue
            factor = calibration_factor(rows[:i], model)
            if factor is not None:
                figures.append(kwh * factor)
        if len(figures) >= MIN_BLEND_MODELS:
            out[day] = float(np.mean(figures))
    return pd.Series(out)


BRIGHT_DAY_KWH = 17.0      # a day the forecast puts at this or more counts as bright


def report(label, forecast, actual, start, parity=None):
    x = pd.DataFrame({"forecast": forecast, "actual": pd.Series(actual)}).dropna()
    x = x[x.index >= start]
    if parity:
        want = 1 if parity == "odd" else 0
        x = x[[pd.Timestamp(d).dayofyear % 2 == want for d in x.index]]
    err = x.forecast - x.actual
    month = pd.Series([d.strftime("%m") for d in x.index], index=x.index)
    by_month = err.abs().groupby(month).mean().round(2).to_dict()
    print(f"{label:<34} days {len(x):>3}  mean error {err.abs().mean():.2f} kWh  "
          f"bias {err.mean():+.2f}  by month {by_month}")
    # The lean by how bright the FORECAST put the day. Never by how the day
    # turned out: the sunniest days by outcome are short of any forecast.
    for name, part in (("put at 17 kWh or more", x[x.forecast >= BRIGHT_DAY_KWH]),
                       ("put at 5 to 17 kWh", x[(x.forecast >= 5) & (x.forecast < BRIGHT_DAY_KWH)])):
        if len(part):
            e = part.forecast - part.actual
            print(f"{'':<34}   {name}: days {len(part):>3}  mean error {e.abs().mean():.2f}  "
                  f"bias {e.mean():+.2f}")


def cmd_backtest(args):
    with open(args.archive, encoding="utf-8") as fh:
        archive = json.load(fh)
    with open(args.history, encoding="utf-8") as fh:
        actual = {datetime.strptime(r["date"], "%Y-%m-%d").date(): r["pv_kwh"]
                  for r in json.load(fh) if r.get("pv_kwh")}
    start = datetime.strptime(args.start, "%Y-%m-%d").date()

    def load(path):
        mask, why = solar_shade.load_mask(path)
        if mask is None:
            sys.exit(f"{path}: {why}")
        return mask

    now = blended(day_totals(model_hours(archive, None, args.lat, args.lon)), actual)
    report("as now, no grid", now, actual, start)
    with_grid = blended(day_totals(model_hours(archive, load(args.mask), args.lat, args.lon)),
                        actual)
    report("with the grid", with_grid, actual, start)
    for built_on, scored_on, path in (("odd", "even", args.odd), ("even", "odd", args.even)):
        if not path:
            continue
        split = blended(day_totals(model_hours(archive, load(path), args.lat, args.lon)), actual)
        report(f"as now, {scored_on} days", now, actual, start, scored_on)
        report(f"grid from {built_on} days, {scored_on} days", split, actual, start, scored_on)


# ============================================================
# Entry point
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="Build, check and back-test the solar shade grid (see docs/solar-shade.md).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def site(p):
        p.add_argument("--lat", type=float, required=True)
        p.add_argument("--lon", type=float, required=True)

    def history(p):
        p.add_argument("--db", required=True, help="SQL Logger's SQLite file (opened read-only)")
        p.add_argument("--device", type=int, required=True, help="the inverter device's id")

    p = sub.add_parser("rank")
    history(p)
    site(p)
    p.add_argument("--top", type=int, default=30)
    p.set_defaults(run=cmd_rank)

    p = sub.add_parser("build")
    history(p)
    site(p)
    p.add_argument("--clear-days", default="", help="comma-separated YYYY-MM-DD")
    p.add_argument("--export-cap-w", type=float, required=True,
                   help="the export limit in watts (0 if there is none)")
    p.add_argument("--parity", choices=("odd", "even"))
    p.add_argument("--season", choices=("leaf", "bare"), help="measure from this half of the year first")
    p.add_argument("--show", action="store_true")
    p.add_argument("--out", required=True)
    p.set_defaults(run=cmd_build)

    p = sub.add_parser("fetch")
    site(p)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(run=cmd_fetch)

    p = sub.add_parser("backtest")
    site(p)
    p.add_argument("--archive", required=True)
    p.add_argument("--history", required=True, help="a copy of daily_history.json")
    p.add_argument("--mask", required=True)
    p.add_argument("--odd")
    p.add_argument("--even")
    p.add_argument("--start", default="2026-08-14")
    p.set_defaults(run=cmd_backtest)

    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
