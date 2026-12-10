#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    solar_shape.py
# Description: When in the day the solar forecast's energy arrives. Two corrections,
#              both pure functions with no network or Indigo: which clock hour an
#              Open-Meteo figure belongs to, and a factor per hour of the day learnt
#              from this house's own generation record.
# Author:      CliveS & Claude Fable 5.2
# Date:        10-12-2026 14:00
# Version:     1.0
#
# 1. WHICH HOUR A FIGURE BELONGS TO
#
# Open-Meteo's hourly radiation is the mean of the hour BEFORE the timestamp
# (https://open-meteo.com/en/docs, read 10-Dec-2026: global_tilted_irradiance,
# "Preceding hour mean"; "Solar radiation is averaged over the past hour"). The
# plugin read each figure as the hour AFTER its timestamp, so every forecast hour
# sat one hour late, all year. hour_start_key() gives the key of the hour that ENDS
# at the label, which is the hour the figure is for.
#
# The labels are not true local time either. Open-Meteo applies ONE UTC offset to a
# whole reply, the offset in force when the request is made (measured 10-Dec-2026:
# a July day fetched in December came back with utc_offset_seconds 0, identical to
# timezone=GMT). So a day on the far side of a clock change is labelled an hour out.
# The key is therefore worked out through UTC from the time the data was fetched.
#
# 2. A FACTOR PER HOUR OF THE DAY
#
# What is left after (1) is this house: shade at one end of the day, panels that do
# better than the model at another. hour_factors() learns one factor per UTC hour
# (the sun does not change its clocks) from the last 28 days of hourly actual and
# forecast, comparing SHAPE only: each day's forecast is first scaled to that day's
# actual total, so a cloudy day's error in size teaches nothing about time of day.
# apply_factors() then moves a day's energy between its hours and leaves the day's
# total exactly as it was. The day's size stays the model blend's job.
#
# WHAT IS APPLIED, AND THE EVIDENCE (10-Dec-2026)
#
# (1) is applied. (2) is learnt, recorded and shown by the menu item, and NOT
# applied to the forecast: APPLY_LEARNT_FACTORS below is False.
#
# Forecast test: 100 days, 9 Jun to 9 Dec 2026, Open-Meteo's archive of day-ahead
# forecasts against the half-hourly generation record. Energy the forecast put in
# the wrong hour, kWh a day, with the plugin's own day totals:
#     as the plugin ran                 9.24
#     hour ending at the label          7.61   (gain 1.63, 95% range 1.09 to 2.19,
#                                              better on 77 of 100 days)
# and on the 72 of those days with 28 days of record behind them:
#     as the plugin ran 7.38, relabel 5.90, relabel and learnt factors 5.53
#     (the factors' own gain 0.36, 95% range 0.15 to 0.58).
# The forecast for 4pm to 7pm read 1.2 kWh a day too high as the plugin ran and
# 0.4 too low after the relabel.
#
# Decision test: the real planner (flux_strategy.plan) replayed at 2am and 4pm on
# 30 Flux days, 3 Oct to 8 Dec, with each shape of the same day total, against
# the answer the shape the panels really had would give:
#     2am charge target   old keys 1.7 points out (always high), relabel 0.5
#     4pm sale            old keys 0.68 kWh too much sold, relabel 0.12
#     learnt factors      no change to the sale; the charge target no nearer
#                         (0.07 points further, within the noise)
# The daytime manager reads the same hours as "solar still to come today". On
# the 100 days that figure read 2.0 to 2.8 kWh too high from every hour between
# 9am and 4pm as the plugin ran, and within 0.8 kWh after the relabel (mean error
# from 1pm: 3.39 to 1.98 kWh, gain 1.41, 95% range 0.88 to 1.95). Its decisions
# were not replayed. By season its input is nearer the truth in summer and winter
# at every hour tested and in September and October from 1pm, and FURTHER from it
# on September and October mornings (from 10am: mean error 2.21 before, 3.05
# after, reading about 2 kWh low). The best fit on the 100 days is three quarters
# of an hour, not the full hour; the full hour is what Open-Meteo documents.
# docs/solar-time-of-day.md has the tables and the limits.
#
# So the relabel is evidence-backed for the forecast and for both decisions, and
# the factors improve the forecast's mornings without improving a decision. They
# stay off until a replay shows a gain. tools/solar_shape_backtest.py re-runs the
# check of this file's own path on the plugin's hourly record; that record leaves
# out every hour the inverter was limited, which is most hours from 3pm, so it
# shows the factors' gain (0.19 kWh a day) and cannot show the relabel's.

from datetime import datetime, timedelta, timezone

from london_time import london_localise, to_london

# The learnt factors change the forecast's hours only when this is True. See the
# evidence above before changing it; nothing else needs to change with it.
APPLY_LEARNT_FACTORS = False

SHAPE_WINDOW_DAYS   = 28     # days of record a factor is learnt from
SHAPE_MIN_DAYS      = 10     # fewer usable days than this and nothing is corrected
SHAPE_MIN_DAY_KWH   = 2.0    # a day with less sun or less forecast than this teaches nothing
SHAPE_MIN_HOUR_KWH  = 1.0    # forecast energy an hour needs across the window to earn a factor
SHAPE_MIN_DAY_HOURS = 3      # usable daylight hours a day needs to count
SHAPE_FACTOR_MIN    = 0.5
SHAPE_FACTOR_MAX    = 1.5
# An hour in which the inverter was turning sun away (the export cap, a full
# battery) for longer than this says nothing about the weather or the roof.
CLIPPED_MINUTES_MAX = 5.0

KEY_FORMAT = "%Y-%m-%d %H:%M:%S"


# ============================================================
# 1. Which hour a figure belongs to
# ============================================================

def _parse_label(label):
    """An Open-Meteo time label, "YYYY-MM-DDTHH:MM" (a space is accepted), or None."""
    text = str(label).replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def reply_offset(fetched_at):
    """The UTC offset Open-Meteo stamped on a reply fetched at `fetched_at` (epoch s).

    London's offset at that moment, because that is the one offset the whole reply
    carries. None when no zone is available.
    """
    try:
        local = to_london(datetime.fromtimestamp(float(fetched_at), tz=timezone.utc))
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    offset = local.utcoffset() if local is not None else None
    # to_london hands back the UTC value unchanged when it has no zone: an offset
    # of zero from a datetime still in UTC is "no answer", not "GMT".
    if offset is None or local.tzinfo is timezone.utc:
        return None
    return offset


def hour_start_key(label, fetched_at):
    """The bucket key ("YYYY-MM-DD HH:00:00", London wall time) of the hour a figure is for.

    `label` is the reply's timestamp, which marks the END of the hour the figure
    averages, written in the reply's one fixed offset. `fetched_at` is when the
    reply was fetched. Returns None for a label that cannot be read.

    Without a zone the answer is the label less one hour: right on every day
    except those a clock change separates from the fetch.
    """
    naive = _parse_label(label)
    if naive is None:
        return None
    offset = reply_offset(fetched_at)
    try:
        if offset is None:
            return (naive - timedelta(hours=1)).strftime(KEY_FORMAT)
        end_utc = (naive - offset).replace(tzinfo=timezone.utc)
        start   = to_london(end_utc - timedelta(hours=1))
        return start.replace(tzinfo=None).strftime(KEY_FORMAT)
    except (OverflowError, ValueError):
        return None                                     # a date at the edge of the calendar


def utc_hour_of_key(key):
    """The UTC hour (0-23) a bucket key's hour starts in, or None.

    The repeated hour on the autumn clock-change night reads as its second, GMT
    occurrence; the sun is down for both.
    """
    try:
        naive = datetime.strptime(str(key), KEY_FORMAT)
        local = london_localise(naive)
        if local is None:
            return None
        return local.astimezone(timezone.utc).hour
    except (OverflowError, ValueError):
        return None


# ============================================================
# 2. A factor per hour of the day
# ============================================================

def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def tracking_days(rows):
    """{date: {utc_hour: (actual_kwh, forecast_kwh)}} from intraday_pv_tracking.json.

    Each row is written at the first tick of a local hour and carries the day's
    totals so far, so two rows an hour apart give that hour's figures. Only hours
    the inverter took all the sun in are kept (see CLIPPED_MINUTES_MAX).

    Two kinds of row are read:
      * a row with "fc_base_kwh" (5.152.0 on): the forecast for the hour just ended,
        before these factors, on the corrected hour keys. Used as it stands.
      * an older row: the forecast is the difference of the running "forecast_kwh",
        which was summed on the old keys, one hour late. The energy the old code
        gave local hour h+1 is the forecast for hour h, so the pair is taken one
        hour on, and only when neither hour was clipped (the running sums stop
        while the inverter is turning sun away).
    """
    by_day = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            by_day.setdefault(str(row["date"]), {})[int(row["hour"])] = row
        except (KeyError, TypeError, ValueError):
            continue
    out = {}
    for day, hours in by_day.items():
        try:
            midnight = datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            continue

        def step(hour, field, hours=hours):
            """This local hour's share of a running total, or None."""
            a, b = hours.get(hour), hours.get(hour + 1)
            if a is None or b is None:
                return None
            x, y = _number(a.get(field)), _number(b.get(field))
            if x is None or y is None or y < x:
                return None
            return y - x

        usable = {}
        for hour in range(0, 23):
            actual  = step(hour, "pv_today_kwh")
            clipped = step(hour, "clipped_min")
            if actual is None or clipped is None or clipped > CLIPPED_MINUTES_MAX:
                continue
            closing = hours.get(hour + 1) or {}
            if "fc_base_kwh" in closing:
                forecast = _number(closing.get("fc_base_kwh"))
            elif "fc_base_kwh" in (hours.get(hour + 2) or {}):
                # The hour the plugin was upgraded in: the running sum changed
                # from the old keys to the new part-way through. Not usable.
                forecast = None
            else:
                forecast     = step(hour + 1, "forecast_kwh")
                next_clipped = step(hour + 1, "clipped_min")
                if next_clipped is None or next_clipped > CLIPPED_MINUTES_MAX:
                    forecast = None
            if forecast is None or forecast < 0:
                continue
            utc_hour = utc_hour_of_key((midnight + timedelta(hours=hour)).strftime(KEY_FORMAT))
            if utc_hour is None:
                continue
            usable[utc_hour] = (actual, forecast)
        if usable:
            out[day] = usable
    return out


def hour_factors(days, before_date):
    """({utc_hour: factor}, days_used) from the SHAPE_WINDOW_DAYS before `before_date`.

    `days` is tracking_days()' result; `before_date` a "YYYY-MM-DD" string. The day
    itself is never part of its own evidence. An empty dict means "correct
    nothing": too few days, or no hour with enough forecast behind it. An hour
    with no factor is left alone, which is a factor of exactly one.
    """
    try:
        cutoff = datetime.strptime(str(before_date), "%Y-%m-%d")
    except ValueError:
        return {}, 0
    first = (cutoff - timedelta(days=SHAPE_WINDOW_DAYS)).strftime("%Y-%m-%d")
    last  = cutoff.strftime("%Y-%m-%d")
    actual_sum   = {}
    forecast_sum = {}
    used = 0
    for day in sorted(days or {}):
        if not (first <= day < last):
            continue
        hours    = days[day]
        actual   = sum(a for a, _f in hours.values())
        forecast = sum(f for _a, f in hours.values())
        daylight = sum(1 for a, f in hours.values() if a > 0 or f > 0)
        if (actual < SHAPE_MIN_DAY_KWH or forecast < SHAPE_MIN_DAY_KWH
                or daylight < SHAPE_MIN_DAY_HOURS):
            continue
        used += 1
        scale = actual / forecast          # shape only: the day's size is not judged here
        for hour, (a, f) in hours.items():
            actual_sum[hour]   = actual_sum.get(hour, 0.0) + a
            forecast_sum[hour] = forecast_sum.get(hour, 0.0) + f * scale
    if used < SHAPE_MIN_DAYS:
        return {}, used
    factors = {}
    for hour, forecast in forecast_sum.items():
        if forecast >= SHAPE_MIN_HOUR_KWH:
            factors[hour] = round(max(SHAPE_FACTOR_MIN,
                                      min(SHAPE_FACTOR_MAX, actual_sum[hour] / forecast)), 3)
    return factors, used


def apply_factors(bucket, factors):
    """A copy of one day's bucket ({key: Wh}) reshaped by `factors`, total unchanged.

    Every hour is multiplied by its factor and the day is then scaled back to the
    total it had, so energy only moves between hours. Whole Wh, like the buckets;
    the rounding remainder goes to the largest hour so the sum is exact. The
    bucket is returned unchanged (a copy) when there is nothing to do.
    """
    out = dict(bucket or {})
    if not factors or not out:
        return out
    total = 0.0
    shaped = {}
    for key, wh in out.items():
        value = _number(wh)
        if value is None or value < 0:
            return dict(bucket)          # an unreadable hour: leave the whole day alone
        total += value
        hour = utc_hour_of_key(key)
        shaped[key] = value * float(factors.get(hour, 1.0)) if hour is not None else value
    shaped_total = sum(shaped.values())
    if total <= 0 or shaped_total <= 0:
        return out
    scale = total / shaped_total
    for key in shaped:
        out[key] = int(round(shaped[key] * scale))
    drift = int(round(total)) - sum(out.values())
    if drift:
        biggest = max(out, key=lambda k: out[k])
        out[biggest] = max(0, out[biggest] + drift)
    return out


def _spoken_hour(hour):
    """A UTC hour of the day as a London clock time today: "9am", "12 noon", "3pm"."""
    now_local = to_london(datetime.now(timezone.utc).replace(
        hour=int(hour), minute=0, second=0, microsecond=0))
    h = now_local.hour if now_local is not None else int(hour)
    if h == 0:
        return "midnight"
    if h == 12:
        return "12 noon"
    return f"{h}am" if h < 12 else f"{h - 12}pm"


def describe(factors, days_used, applied=None):
    """The factor table as sentences, for the menu item and the log."""
    if applied is None:
        applied = APPLY_LEARNT_FACTORS
    if not factors:
        if days_used:
            return [f"There are no time-of-day factors yet: the record has {days_used} "
                    f"usable days and {SHAPE_MIN_DAYS} are needed."]
        return ["There are no time-of-day factors yet: there is no hourly record to "
                "learn from."]
    if applied:
        lines = [f"Learnt from {days_used} days of this house's own generation and in use. "
                 f"Each hour of the forecast is multiplied by its figure and the day's "
                 f"total is then put back to what it was, so energy only moves between "
                 f"hours:"]
    else:
        lines = [f"Learnt from {days_used} days of this house's own generation. They are "
                 f"shown for information and are not applied to the forecast: a replay "
                 f"of the charge and sale decisions found no gain from them. What the "
                 f"panels did in each hour, against the forecast for it:"]
    for hour in sorted(factors):
        factor = factors[hour]
        if abs(factor - 1.0) < 0.05:
            verdict = "about as forecast"
        elif factor < 1.0:
            verdict = f"{round((1.0 - factor) * 100)}% less than forecast"
        else:
            verdict = f"{round((factor - 1.0) * 100)}% more than forecast"
        lines.append(f"  the hour from {_spoken_hour(hour)}: {verdict} (x{factor:.2f})")
    return lines
