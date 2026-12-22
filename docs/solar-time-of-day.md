---
title: Solar forecast, time of day
parent: Technical notes
nav_order: 4
---

# The solar forecast's time of day

Written 10 December 2026 for version 5.152.0. This is the working note behind two changes to the solar forecast: which clock hour each Open-Meteo figure belongs to, and a table of factors per hour of the day learnt from the house's own generation. The first is applied. The second is learnt and shown, and is not applied. The code is `solar_shape.py`; the reasons are below.

## What was wrong

Open-Meteo's hourly radiation figures are the mean of the hour **before** the timestamp. Its documentation says so for `global_tilted_irradiance` ("preceding hour mean"). The plugin had filed each figure under the hour **after** its timestamp, so every forecast hour sat one hour late, all year.

The timestamps are not true local time either. A request with `timezone=Europe/London` gets one UTC offset for the whole reply, the offset in force on the day of the request. A July day fetched in December came back with `utc_offset_seconds` 0, the same as `timezone=GMT`. So a day on the far side of a clock change is labelled an hour out. That was measured on history. It cannot be measured for a forecast that crosses a future clock change until the next one, in March 2027, so for forecasts it is taken from the same behaviour and is not yet proven. Each reply states its own offset, and the plugin now logs a warning, once a day, if that is ever not the offset the hours were keyed on.

`solar_shape.hour_start_key()` now gives each figure the key of the hour that ends at its label, worked out through UTC from the time the data was fetched. The forecast carries `hourKeys: "start"`, and a disk cache without it is not served.

## The tests

Four tests, each against what the panels really did. None wrote to the inverter or the live server; they ran on copies of the plugin's records.

**1. The forecast, on 100 days.** Open-Meteo's archive of day-ahead forecasts for the four arrays, 9 June to 9 December 2026, against the half-hourly generation record, on days with a full record. The score is the energy the forecast put in the wrong hour, in kWh a day, with the plugin's own day totals.

| | Wrong-hour energy, kWh a day |
|---|---|
| As the plugin ran | 9.24 |
| Hour ending at the label | 7.61 |

The gain is 1.63 kWh a day (95% range 1.09 to 2.19), and the relabel was better on 77 of the 100 days. The forecast for 4pm to 7pm read 1.2 kWh a day too high as the plugin ran, and 0.4 too low after. Before 10am it read 1.9 too low, and 0.7 too high after.

Two cautions on that figure. On 82 of the 100 days the house was exporting at its 4 kW limit for part of the day. In summer the panels may have been held back in those hours, so the record is not what the sun offered; from October most of those hours are the battery's 4pm sale, where nothing is held back. With all of them left out the gain is 1.33 kWh a day (0.79 to 1.87). And a full hour is not the best fit: moving the forecast three quarters of an hour scores 7.36, a little better than the full hour's 7.61. So the relabel goes about a quarter of an hour too far for this house. The cause is not established; morning shade is one candidate. The full hour is used because it is what Open-Meteo documents, and a part-hour shift would be a number fitted to 100 days.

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

In September and October the relabel is **worse** from 9am to noon: the solar still to come reads about 2 kWh too low, where the old keys read about right. From 2pm it is better in every season (in September and October, 2.30 against 1.19); at 1pm in those two months it is 2.14 against 1.82, which is not clear of zero. The learnt factors recover only part of it (3.05 to 2.74 from 10am) and cost a little in the other seasons, so they do not settle it. This test leaves out the day's tracking factor, which the manager multiplies in. The section on the tracking factor below measures that on a different sample, the plugin's own record: there the forecast alone is about level and the factor takes about 2 kWh off. How the two effects add was not measured.

**3. The two Flux decisions, on 30 days.** The real planner, `flux_strategy.plan()`, was run at 2:01am and 4:01pm on each of 30 Flux days, 3 October to 8 December, with the day's actual battery level, the house's own half-hourly pattern from the 28 days before, the site's real settings, and the same day total in each shape. Each answer was compared with the one the planner gives for the shape the panels really had.

| | Old keys | Relabel | Relabel and learnt factors |
|---|---|---|---|
| 2am charge target, points from the right answer | 1.70, never low | 0.53 | 0.60 |
| 4pm sale, kWh from the right answer | 0.68, never too little | 0.12 | 0.12 |

The relabel moves the charge target 1.17 points nearer (95% range 0.50 to 1.83; nearer on 12 days, further on 2) and the sale 0.55 kWh nearer (0.37 to 0.74; nearer on 23, further on 1). After it the sale is out either way (too much on 3 days, too little on 4, 0.01 kWh too little on average). The learnt factors do not move the sale at all, and leave the charge target 0.07 points further off, which is within the noise.

On 15 of the 30 days all three shapes gave the same charge target (on 14 of them the right one), so the test rests on the other 15. The test also leaves out the day's tracking factor, which by 4pm would make the sale a few tenths of a kWh smaller. The old keys were never below the right answer; the relabel was below it on 5 days, by up to 4 points, and above it on 5. A target set too low means a little less bought at 2am than the day turned out to need. There is no summer day in this test: Flux began on 17 September.

**4. The day's own tracking.** Through the morning the plugin compares the solar so far with the forecast so far and scales the rest of the day. With the old keys the forecast-so-far was an hour short, so the ratio read high. Over all the days, the error of the ratio against the day's final ratio (mean log error) fell with the relabel: 0.24 to 0.18 at 11am UTC and 0.22 to 0.12 at noon. In September and October at 10am UTC it rose, 0.25 to 0.33.

## The tracking factor, and the check that changed with it

The ratio in test 4 becomes the tracking factor, which the daytime manager multiplies into every forecast hour still to come. This house's mornings are shaded, so before noon the panels run behind a forecast that does not know it. On the old keys the forecast-so-far was an hour short, which happened to cancel that. On the right keys the factor reads low through the morning and recovers after noon. From the plugin's own hourly record, September and October (44 days):

| At | Mean factor, old keys | Mean factor, new keys | Days at the 0.6 floor, new keys |
|---|---|---|---|
| 10am | 1.02 | 0.84 | 7 |
| 11am | 1.05 | 0.82 | 8 |
| noon | 1.07 | 0.84 | 4 |

On the 34 of those days the inverter was free until 3pm, the solar from 11am to 3pm as the manager reads it (forecast times factor) went from 0.8 kWh too high to 2.0 too low, and its mean error from 2.23 to 3.21 kWh. The forecast alone, without the factor, was about level on the new keys (0.4 too low). In November and December the factor barely moves (0.94 to 0.97 against 1.00 to 1.03) and the mean error moves by 0.05 kWh or less either way (0.72 to 0.77 from 11am, 0.48 to 0.45 from noon), so little of this bites in winter.

What a low morning factor does, by reader:

- **The export hold-back** starts later or stands down on marginal days. That keeps energy in the battery.
- **The 4pm sale** sells a few tenths of a kWh less.
- **The clip check** is the one that could waste sun, and it is the one that was changed. Before filling to 100% the manager checks that no hour left in the day, scaled by the factor and a gust margin, can exceed the house's use plus the 4 kW export limit (`battery_manager._flux_clip_risk_passed`). A low morning factor talked it into "safe" on days whose afternoon still went over the line. Replayed on the forecast archive for September and October (30 days, 11 with an hour over 4.5 kW still to come at 10am):

| Called safe with such an hour still to come, days | 9am | 10am | 11am | noon |
|---|---|---|---|---|
| Old keys | 3 | 2 | 0 | 0 |
| New keys, factor as it was | 6 | 10 | 8 | 7 |
| New keys, factor held at one or above | 3 | 3 | 3 | 3 |

(Hours are UTC plus one, as on the clock in those months.) From 5.152.0 the factor may raise the forecast in this check and never lower it. In summer the same change gives 3 or 4 such days of 49 at each hour, against 3 or 4 on the old keys; in November and December no day is called differently. Erring towards "not safe" costs the last five points sold at the export rate where they could have been banked, and on such a day a free Happy Hour fills to 95% and not 100%, because it asks the same check. At 11am and noon three of the 30 days are still called safe wrongly, where the old keys had none. The replay is crude: day-ahead curves, hourly means, the house taken as a flat 0.5 kW. With the shade grid in, that comes down to one day at 11am and noon and two at 9am and 10am (61 days in September and October, 24 or 25 of them at risk).

## Why the factors are not applied

After the relabel, what is left is the house: the hour from 8am gives about half what the forecast says and the hours around noon about a tenth more. `hour_factors()` learns one factor per UTC hour from the last 28 days, comparing shape only, and `apply_factors()` moves a day's energy between its hours without changing the day's total.

On the forecast alone the factors help: on the 72 days with 28 days of record behind them, wrong-hour energy went 7.38 as the plugin ran, 5.90 with the relabel, and 5.53 with the factors as well (their own gain 0.36, 95% range 0.15 to 0.58). But test 3 shows no gain in either decision. The brief for this work was that nothing changes a charge or a sale without evidence, so `solar_shape.APPLY_LEARNT_FACTORS` is `False`. The factors are learnt each day, kept with the forecast, and shown by **Show Solar Time-of-Day Table**. Turning them on is a one-line change, and should follow a replay that shows a gain.

## The daytime manager, replayed

Added 22 December 2026, on the code of 5.153.2. This note had said that the daytime manager's own decisions still had to be replayed on real days, first because the tracking factor read low on shaded mornings, and then with [the shade grid](solar-shade.md) in. This is that replay.

Each of 128 days, 15 August to 20 December 2026, went through the plugin's own code (`battery_manager` and `flux_strategy`) in quarter-hour steps. The sun and the house's use were the metered ones, the forecast was that day's own day-ahead one scaled as the plugin scales it, and the shade grid was always one built without the day in question. Every day ran seven ways:

| | The forecast and the rules |
|---|---|
| A | Open sky, as 5.152 ran |
| B | With the grid, as 5.153 runs |
| C | B, with the tracking factor allowed to lower the clip check's forecast again |
| D | B, with no tracking factor at all |
| E | The day's sun known in advance: the most any forecast could be worth |
| X and Y | B's forecast halved, and doubled: controls, to show that the replay can tell a bad forecast from a good one |

The rule was set before any of it was run: change the plugin only if C or D beat B by 1p a day or more, clear of chance, wasted no more sun, and was worse in no month.

What each was worth against B, in pence a day, with the 95% range. The three columns are the days run in a row, each day started from the battery level on record, and the same with the house's use known in advance:

| | Days in a row | From the level on record | House's use known |
|---|---|---|---|
| A, open sky | -0.31 (-1.00 to +0.36) | -0.34 (-1.01 to +0.25) | +0.08 (-0.24 to +0.42) |
| C, factor may lower | -0.01 (-0.02 to 0.00) | +0.08 (-0.02 to +0.27) | -0.01 (-0.02 to 0.00) |
| D, no factor | +0.08 (-0.18 to +0.38) | -0.01 (-0.20 to +0.24) | -0.04 (-0.26 to +0.19) |
| E, sun known | +2.01 (+0.44 to +3.93) | +1.51 (0.00 to +3.40) | +0.44 (-0.32 to +1.34) |
| X, half | -20.65 | -15.89 | -16.82 |
| Y, double | -24.93 | -24.74 | -26.92 |

So nothing changes. The autumn gives no reason to change the daytime rules, and it could not have given one:

- **The tracking factor in the clip check.** Twelve days were sunny enough for the check to act before the battery is full. The old rule and the new one chose differently on one to five of them, and the gaps ran from 0.6p a day worse to 0.9p better. April to mid-August has most of the days that will decide it.
- **The shade grid** is worth about 0.3p a day in these decisions, and that could be chance. All of it comes from the 2am charge on four days in October and November, and there is nothing left of it when the house's use is known in advance. On the 12 sunny days open sky did better, by 1.4p to 2.2p a day, on too few days to mean much. The grid is there to have the forecast right.
- **A better forecast** has little left to win. Knowing the day's sun exactly was worth between about 0.4p and 2p a day, nearly all of it at the 2am charge on five days in late September and October. On the 12 sunny days it did worse than the plugin, by 1.5p to 4p a day, which was not followed up.

How far to trust it. Started at 5am from the battery level on record, the replay is about a point under the house at 4pm, a point or so either way (64 ordinary Flux days). That checks the energy sums and not the daytime rules, and it covers only one of the 12 sunny days. Its own overnight charge ends about 5 points higher than the house's did (3 to 8 by month), and why is not known. Every way of running it does the same, so the comparison stands.

What it cannot say:

- The clip check can act before the battery is full only on a day forecast at 40 kWh or more, because the bank-first hold covers the rest. The last of the 12 was on 22 September. The replay will be run again on April to July, with the rebuild of the shade grid on 8 July 2027.
- It leaves out free hours, Saving Sessions, paid grid events and storms, and plans all day from the day-ahead forecast. Every day is priced at September 2026's Flux rates. December's are about 5% higher and give the same answers.
- On an hour when the inverter was holding the panels back, the metered sun is a floor. With those hours lifted to what the forecast's shape says was there, the answers are the same (C 0.00, D -0.02, E +1.55).

## The limits of this evidence

- The archive holds day-ahead forecasts. The plugin plans from forecasts fetched the same day, which are a little better, so the sizes above are a guide and not a promise.
- Test 3 used the Flux prices from the test fixtures, which have the shape of the real ones, and 30 days is a small sample.
- The daytime manager's own decisions were not replayed for 5.152.0, apart from the clip check above. They have been since: see "The daytime manager, replayed".
- Test 3 has no day before 3 October, and no summer day.
- The plugin's own hourly record (`intraday_pv_tracking.json`) keeps only the hours when the inverter was free to take all the sun. From about 3pm most hours are missing, because the battery is full or the peak sale is running. Those are the hours the old keys got most wrong, so on that record the relabel scores level with the old keys (1.62 against 1.62 kWh a day in the wrong hour) while the factors gain 0.17. `tools/solar_shape_backtest.py` re-runs that check on a copy of the record.

## What else the change touched

One reader took the last forecast key with sun in it as dusk. Under the old keys that key was the end of the last hour of sun, so it was right; under the new keys it is the start, and the last hour of sun would have been called dark. `_event_is_daytime`, which decides whether a grid event or Saving Session may use the mode that lets the panels run, now adds the hour, as `battery_manager` already did. Found in review, before release. The dawn edge moves the other way and is now right: the first hour of sun used to be called dark.

On the day of the upgrade the tracking sums made so far that day are on the old keys. The plugin drops them once and starts the day's ratio again, so there is no tracking ratio for an hour or two after the first start on 5.152.0.

## The hourly record

From 5.152.0 each row of `intraday_pv_tracking.json` also carries `fc_base_kwh`: the forecast for the hour just ended, before any learnt factor, on the new keys. The factors are learnt from that, so they would not feed on themselves if they were switched on. Rows written before the upgrade carry a running forecast on the old keys; `tracking_days()` reads those one hour on, and leaves out the hour of the upgrade itself.
