#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    solar_shape_backtest.py
# Description: Walk-forward check of the time-of-day solar correction against the
#              plugin's own hourly record (intraday_pv_tracking.json). Reads one
#              file, writes nothing, needs no network and no Indigo.
# Author:      CliveS & Claude Fable 5.2
# Date:        10-12-2026 14:30
# Version:     1.0
#
# Run it on a COPY of the record:
#     python3 tools/solar_shape_backtest.py /path/to/copy/of/intraday_pv_tracking.json
#
# For every day in the record it compares three forecasts of WHEN the day's sun
# arrives with what the panels did, hour by hour, each scaled to the day's actual
# total so only the timing is judged:
#     old      the hours as the plugin read them up to 5.151.1 (one hour late)
#     relabel  each figure in the hour that ends at its label (5.152.0)
#     learnt   the relabel, then the factors learnt from the 28 days BEFORE that day
# The score is the energy put in the wrong hour: half the sum of the hourly gaps.
# A day's factors never see that day, so this is what the plugin would have had.
#
# This is the check of the code path that ships. The wider back-test that the
# decision to ship rests on used Open-Meteo's archive of day-ahead forecasts and
# the half-hourly generation record over 100 days; its method and figures are in
# docs/solar-time-of-day.md.
#
# WHAT THIS RECORD CANNOT SEE. It keeps only the hours in which the inverter was
# free to take all the sun. From about 3pm most hours are missing, because the
# battery is full or the peak sale is running, and those are the hours the old
# keys got most wrong. So on this record "old" and "relabel" score about the
# same, and the gain from the relabel shows in the archive back-test and in the
# replay of the 2am charge and the 4pm sale, not here. Read this tool's output
# as a check of the learnt factors, and of nothing having broken.

import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "SigenEnergyManager.indigoPlugin",
                                "Contents", "Server Plugin"))

import solar_shape  # noqa: E402


def wrong_hour_kwh(forecast, actual):
    """Half the summed hourly gap after scaling the forecast to the actual total."""
    total_f, total_a = sum(forecast.values()), sum(actual.values())
    if total_f <= 0 or total_a <= 0:
        return None
    scale = total_a / total_f
    hours = set(forecast) | set(actual)
    return 0.5 * sum(abs(forecast.get(h, 0.0) * scale - actual.get(h, 0.0)) for h in hours)


def main(path):
    with open(path, "r", encoding="utf-8") as fh:
        days = solar_shape.tracking_days(json.load(fh))
    rows = []
    for day in sorted(days):
        hours = days[day]
        actual  = {h: a for h, (a, _f) in hours.items()}
        relabel = {h: f for h, (_a, f) in hours.items()}
        if sum(actual.values()) < solar_shape.SHAPE_MIN_DAY_KWH:
            continue
        # What the old keys showed: each hour's figure one hour later. Only hours
        # whose neighbour is in the record can be compared, for all three alike.
        old = {h: relabel[h - 1] for h in relabel if (h - 1) in relabel}
        common = set(old)
        if len(common) < solar_shape.SHAPE_MIN_DAY_HOURS:
            continue
        factors, used = solar_shape.hour_factors(days, day)
        learnt = dict(relabel)
        if factors:
            shaped = {h: f * factors.get(h, 1.0) for h, f in relabel.items()}
            total = sum(shaped.values())
            if total > 0:
                learnt = {h: v * sum(relabel.values()) / total for h, v in shaped.items()}
        pick = lambda d: {h: d[h] for h in common}          # noqa: E731
        scores = [wrong_hour_kwh(pick(x), pick(actual)) for x in (old, relabel, learnt)]
        if None in scores:
            continue
        rows.append((day, bool(factors), *scores))

    def report(title, subset):
        if not subset:
            print(f"{title}: no days")
            return
        n = len(subset)
        mean = [sum(r[i] for r in subset) / n for i in (2, 3, 4)]
        print(f"{title}: {n} days. Energy in the wrong hour, kWh a day: "
              f"old {mean[0]:.2f}, relabel {mean[1]:.2f}, learnt {mean[2]:.2f}")
        rng = random.Random(1)
        for name, a, b in (("old -> relabel", 2, 3), ("relabel -> learnt", 3, 4)):
            gains = [r[a] - r[b] for r in subset]
            boots = sorted(sum(rng.choice(gains) for _ in gains) / n for _ in range(4000))
            better = sum(1 for g in gains if g > 0)
            print(f"    {name}: gain {sum(gains) / n:.2f}, 95% range "
                  f"{boots[100]:.2f} to {boots[3899]:.2f}, better on {better} of {n} days")

    report("All days", rows)
    report("Days with learnt factors", [r for r in rows if r[1]])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__ or "usage: solar_shape_backtest.py <intraday_pv_tracking.json>")
        sys.exit(2)
    main(sys.argv[1])
