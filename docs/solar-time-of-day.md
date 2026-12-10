---
title: Solar forecast, time of day
parent: Technical notes
nav_order: 4
---

# The solar forecast's time of day

Written 10 December 2026 for version 5.152.0. This is the working note behind two changes to the solar forecast: which clock hour each Open-Meteo figure belongs to, and a table of factors per hour of the day learnt from the house's own generation. The first is applied. The second is learnt and shown, and is not applied. The code is `solar_shape.py`; the reasons are below.

## What was wrong

Open-Meteo's hourly radiation figures are the mean of the hour **before** the timestamp. Its documentation says so for `global_tilted_irradiance` ("preceding hour mean"). The plugin had filed each figure under the hour **after** its timestamp, so every forecast hour sat one hour late, all year.

The timestamps are not true local time either. A request with `timezone=Europe/London` gets one UTC offset for the whole reply, the offset in force on the day of the request. A July day fetched in December came back with `utc_offset_seconds` 0, the same as `timezone=GMT`. So a day on the far side of a clock change is labelled an hour out. That was measured on history. It cannot be measured for a forecast that crosses a future clock change until the next one, in March 2027, so for forecasts it is taken from the same behaviour and is not yet proven.

`solar_shape.hour_start_key()` now gives each figure the key of the hour that ends at its label, worked out through UTC from the time the data was fetched. The forecast carries `hourKeys: "start"`, and a disk cache without it is not served.

## The tests

Four tests, each against what the panels really did. None wrote to the inverter or the live server; they ran on copies of the plugin's records.

**1. The forecast, on 100 days.** Open-Meteo's archive of day-ahead forecasts for the four arrays, 9 June to 9 December 2026, against the half-hourly generation record, on days with a full record. The score is the energy the forecast put in the wrong hour, in kWh a day, with the plugin's own day totals.

| | Wrong-hour energy, kWh a day |
|---|---|
| As the plugin ran | 9.24 |
| Hour ending at the label | 7.61 |

The gain is 1.63 kWh a day (95% range 1.09 to 2.19), and the relabel was better on 77 of the 100 days. The forecast for 4pm to 7pm read 1.2 kWh a day too high as the plugin ran, and 0.4 too low after. Before 10am it read 1.9 too low, and 0.7 too high after.

Two cautions on that figure. On 82 of the 100 days the house was exporting at its 4 kW limit for part of the day, and in those hours the panels may have been held back, so the record is not what the sun offered. With those hours left out the gain is 1.33 kWh a day (0.79 to 1.87). And a full hour is not the best fit: moving the forecast three quarters of an hour scores 7.36, a little better than the full hour's 7.61. So the relabel goes about a quarter of an hour too far for this house. The cause is not established; morning shade is one candidate. The full hour is used because it is what Open-Meteo documents, and a part-hour shift would be a number fitted to 100 days.

**2. Solar still to come today.** The daytime manager reads the same hours as the solar left in the day. On the same 100 days:

| From | Read too high by, as it ran | After the relabel | Mean error, before and after |
|---|---|---|---|
| 10am | 2.4 kWh | 0.3 too low | 3.89 and 3.17 |
| 1pm | 2.8 kWh | 0.7 too low | 3.39 and 1.98 |
| 4pm | 2.1 kWh | 0.4 too low | 2.18 and 0.98 |

Over all 100 days the gain is clear of zero at every hour from 9am to 5pm (at 1pm, 1.41 kWh, 95% range 0.88 to 1.95). It is not the same in every season:

| Mean error from 10am, kWh | As it ran | After the relabel |
|---|---|---|
| June to August (49 days) | 5.86 | 4.07 |
| September and October (30 days) | 2.21 | 3.05 |
| November and December (21 days) | 1.70 | 1.23 |

In September and October the relabel is **worse** from 9am to noon: the solar still to come reads about 2 kWh too low, where the old keys read about right. From 1pm it is better in every season (in September and October, from 2pm, 2.30 against 1.19). The reason is the quarter hour above together with these mornings: the house gets less sun early than the forecast says, and the old keys' hour of lateness happened to hide it. The learnt factors recover only part of it (3.05 to 2.74 from 10am) and cost a little in the other seasons, so they do not settle it.

**3. The two Flux decisions, on 30 days.** The real planner, `flux_strategy.plan()`, was run at 2:01am and 4:01pm on each of 30 Flux days, 3 October to 8 December, with the day's actual battery level, the house's own half-hourly pattern from the 28 days before, the site's real settings, and the same day total in each shape. Each answer was compared with the one the planner gives for the shape the panels really had.

| | Old keys | Relabel | Relabel and learnt factors |
|---|---|---|---|
| 2am charge target, points from the right answer | 1.70, always high | 0.53 | 0.60 |
| 4pm sale, kWh sold too much | 0.68 | 0.12 | 0.12 |

The relabel moves the charge target 1.17 points nearer (95% range 0.50 to 1.83; nearer on 12 days, further on 2) and the sale 0.55 kWh nearer (0.37 to 0.74; nearer on 23, further on 1). The learnt factors do not move the sale at all, and leave the charge target 0.07 points further off, which is within the noise.

On 14 of the 30 days all three shapes gave the same charge target, so the test rests on the other 16. The old keys were never below the right answer; the relabel was below it on 5 days, by up to 4 points, and above it on 5. A target set too low means a little less bought at 2am than the day turned out to need. There is no summer day in this test: Flux began on 17 September.

**4. The day's own tracking.** Through the morning the plugin compares the solar so far with the forecast so far and scales the rest of the day. With the old keys the forecast-so-far was an hour short, so the ratio read high. The error of the ratio at 11am UTC against the day's final ratio fell from 0.40 to 0.22 (mean log error) with the relabel.

## Why the factors are not applied

After the relabel, what is left is the house: the hour from 8am gives about half what the forecast says and the hours around noon about a tenth more. `hour_factors()` learns one factor per UTC hour from the last 28 days, comparing shape only, and `apply_factors()` moves a day's energy between its hours without changing the day's total.

On the forecast alone the factors help: on the 72 days with 28 days of record behind them, wrong-hour energy went 7.38 as the plugin ran, 5.90 with the relabel, and 5.53 with the factors as well (their own gain 0.36, 95% range 0.15 to 0.58). But test 3 shows no gain in either decision. The brief for this work was that nothing changes a charge or a sale without evidence, so `solar_shape.APPLY_LEARNT_FACTORS` is `False`. The factors are learnt each day, kept with the forecast, and shown by **Show Solar Time-of-Day Table**. Turning them on is a one-line change, and should follow a replay that shows a gain.

## The limits of this evidence

- The archive holds day-ahead forecasts. The plugin plans from forecasts fetched the same day, which are a little better, so the sizes above are a guide and not a promise.
- Test 3 used the Flux prices from the test fixtures, which have the shape of the real ones, and 30 days is a small sample.
- The daytime manager's own decisions were not replayed. Test 2 shows its input is nearer the truth in summer and winter at every hour tested, and in September and October from 1pm, and further from it on September and October mornings, where it now reads about 2 kWh low. Reading low is the direction that keeps energy in the battery; it could also hold back an export ahead of a sunny afternoon. March and April have the same sun as September and October, so that replay should be done before then.
- Test 3 has no day before 3 October, and no summer day.
- The plugin's own hourly record (`intraday_pv_tracking.json`) keeps only the hours when the inverter was free to take all the sun. From about 3pm most hours are missing, because the battery is full or the peak sale is running. Those are the hours the old keys got most wrong, so on that record the relabel scores level with the old keys (1.62 against 1.62 kWh a day in the wrong hour) while the factors gain 0.17. `tools/solar_shape_backtest.py` re-runs that check on a copy of the record.

## What else the change touched

One reader took the last forecast key with sun in it as dusk. Under the old keys that key was the end of the last hour of sun, so it was right; under the new keys it is the start, and the last hour of sun would have been called dark. `_event_is_daytime`, which decides whether a grid event or Saving Session may use the mode that lets the panels run, now adds the hour, as `battery_manager` already did. Found in review, before release. The dawn edge moves the other way and is now right: the first hour of sun used to be called dark.

On the day of the upgrade the tracking sums made so far that day are on the old keys. The plugin drops them once and starts the day's ratio again, so there is no tracking ratio for an hour or two after the first start on 5.152.0.

## The hourly record

From 5.152.0 each row of `intraday_pv_tracking.json` also carries `fc_base_kwh`: the forecast for the hour just ended, before any learnt factor, on the new keys. The factors are learnt from that, so they would not feed on themselves if they were switched on. Rows written before the upgrade carry a running forecast on the old keys; `tracking_days()` reads those one hour on, and leaves out the hour of the upgrade itself.
