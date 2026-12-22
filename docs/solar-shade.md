---
title: Solar forecast, shade
parent: Technical notes
nav_order: 5
---

# What shades the arrays, and how the forecast knows

Written 21 December 2026 for version 5.153.0; the hours were measured again, from the meter, on 22 December. This is the working note behind the shade grid: a measured map, for each array, of how much direct sun gets through from each patch of sky. The forecast now takes the shaded part of the sun off each hour before it turns the hour into kWh.

In short: the grid puts the day's solar in the right hours in every month tested, and it gets the clear winter day nearer. It does not make the day's total better across the whole record, and in September it made it a little worse. The figures for all of that are below.

## What was wrong

Open-Meteo's figure for the light on a tilted panel assumes an open sky. The plugin allowed for shade with one number per array, taken from the installer's survey and applied to every hour of every day. Shade does not work like that. It depends on where the sun is, and it only matters when the sun is out: on a dull day there is no beam to block.

At my house in mid-December the South array is in shade before about 10am, again from about 1:30pm, and partly at midday. On a clear day it got about 59% of the direct sun it could have had on 12 November, 47% on 21 November and 37% on 3 December. The forecast knew none of that, so it read high on clear winter days, and all year it put too much of the day's sun in the early morning.

## How it was measured

The inverter reports the power of each of its four strings, and SQL Logger has kept them since 13 August 2026. One string feeds one array. On a minute when the sun is out, a string's power, less the diffuse light, set against what a clear-sky beam would give at that angle, is the share of the beam that got through. `tools/shade_mask.py build` does this for every minute of the record and files each answer under where the sun was: 5 degrees of bearing by 2 degrees of height. A cell is the median of its minutes and needs eight of them from two different days. Each array's lit cells are then scaled to 1.0, so the grid describes shade and leaves the size of the forecast to the plugin's own scaling.

Two rules decide which minutes count.

**The sun must be vouched for by a string that faces it.** "The sun is out" means the day is one of twelve clear days picked by eye from `tools/shade_mask.py rank`, or that some string facing the sun (cosine of the angle over 0.4) is plainly lit that minute. A string seen at a glancing angle cannot vouch: its share is a small number over a small number, and bright cloud passes for sunshine. An array's own string counts as a witness. In principle that leans its partly shaded cells towards lit, so it was measured: with the array's own word left out, the cells both grids hold moved by 0.005 on the South array and 0.009 on the East, and 160 cells lost their only witness. The lean is too small to see and the lost cells are not, so it stays.

**Minutes the inverter held the panels back are left out.** At the export limit, or on a full battery that has stopped charging, the inverter turns solar away. Every string drops together, and to this sum that looks exactly like shade. It happens on the clearest days at the highest sun, which is where a grid has least other evidence: 8% of the daylight minutes in the record, a fifth of August's and none of December's. A grid built without this rule "measured" half the beam blocked at midday in August and September on the South and West arrays alike. Two arrays on different roofs losing the same share at the same moment is the inverter, not a chimney. That grid scored better against the record than the one that ships, for the wrong reason, and was thrown away. The rule is the plugin's own (`_pv_unclipped`), a little stricter: export at 85% of its limit or more, or a full battery taking nothing, with three minutes either side. A minute when the battery is giving power is not a held one, which the tool first got wrong: see "The build tool, mended" below. As a last check, where two arrays facing more than 60 degrees apart both read a patch of sky at 34 degrees or higher as shaded, that cell is left out of both: one such cell was left after the two rules, due south at 40 degrees, and at the top of its column it would have been carried upward for the whole summer.

A cell is measured, not surveyed, so it also takes up anything else that makes an array give less than its stated tilt and bearing say it should, such as a roof that does not face quite where the quotation says. That is why a grid is only good for the tilt and bearing it was built with, and the plugin will not use it for any other.

## The sum

For one array and one hour:

    blocked = mean over the hour of  max(cos(angle to the sun), 0) x (1 - share that gets through)
    shaded  = max(GTI - DNI x blocked,  min(GTI, DHI x (1 + cos(tilt)) / 2))

GTI is the light on the tilted array, DNI the direct beam measured square-on to the sun, DHI the diffuse light on a flat surface. The plugin now asks Open-Meteo for all three. `DNI x blocked` is the part of the beam that never arrives. The floor is the diffuse light on the tilted array: shade takes the beam and leaves the sky's glow. With no beam, nothing changes.

The sun's place is worked out at six moments in each hour, from the same reading of the hour labels that [the time-of-day note](solar-time-of-day.md) settled. The sums are in `solar_shade.py`, which is plain arithmetic with no Indigo and no network in it.

## Sky the grid has not seen

The grid was built from 13 August to 21 December, so it has never seen the sun higher than about 44 degrees or further round than the autumn sunrise and sunset. For a patch it has not seen:

- a bearing with no cells at all is open sky;
- above the highest cell of a bearing, the highest cell's answer is used;
- below the lowest, the lowest cell's;
- in a gap, the nearest cell's.

One exception is written into the grid by the builder. A bearing at the edge of what the autumn showed, where the sun was only ever caught rising or setting, has cells near the horizon and nothing above. The West array's column at bearing 280 stopped at 4 degrees with a sixth of the beam getting through, and carried upward it would have taken five sixths of the beam off every June evening on the word of whatever stands on the skyline. So where a column's highest cell is below 20 degrees and shaded, the builder writes cells above it that rise to open sky over the next 10 degrees. Six columns have it: two on the West array, three on the garage array and one on the South.

Carrying the highest cell up was tested for the columns that go higher. A grid learnt only from October onward, which tops out at 30 degrees, was judged on August and September, when the sun is above it. Carried up, the hours were worse than with no grid in August (4.46 kWh a day in the wrong hour against 4.26) and better in September (3.72 against 3.97). Faded to open sky over 20 degrees they were better in both (4.15 and 3.48), but the day's total was worse (August 5.00 against 4.66, September 4.83 against 4.47). With the evidence split, the rule stays as it was, and the rebuilds below are what will settle it.

December's lowest sun is mostly not measured. The record has one clear day after 21 November, so along the sun's path on 21 December only about one step in seven on the South array falls in a cell that was measured. The rest take the answer of the cell above or beside them, which is the right way round for a shadow (what blocks the sun at 13 degrees blocks it at 11) and still a fill. A clear day or two around the turn of the year, and a rebuild, would replace it.

What that means through the year, as the share of a clear day's direct beam on each array that the grid takes away:

| | South | West | East | Garage (north-east) |
|---|---|---|---|---|
| 21 December | 42% | 51% | 64% | 93% |
| 21 February, 22 October | 19 to 20% | 16 to 17% | 29 to 30% | 46% |
| 21 March, 22 September | 26% | 9 to 10% | 15% | 37 to 38% |
| 21 June | 25% | 1% | 0% | 16% |

The first three rows come from sky the grid has seen. The June row is not: all of it comes from carrying the highest cell upward, mostly the south-east shade on the South array and the morning shade on the garage array. It is in keeping with the measured rows either side, and it is a guess. From the end of April the sun climbs past anything the grid has seen (its first day, 13 August, has the sun where 29 April does), so the grid will be built again on 27 May 2027 and once more on 8 July, after midsummer. The rule for putting a new one in was fixed on 22 December 2026: on days neither grid was built from it must put at least 0.05 kWh a day less in the wrong hour, clear of chance, be plainly worse in no month, leave the day's total level, and be no worse on last spring and summer. Ship a rebuilt grid with `solar_shade.SHADE_MASK_VERSION` raised by one: that marks every record made with the old grid as being on another scale, and the plugin learns its scaling again from the archive.

## The tests

All of these used Open-Meteo's archive of day-ahead forecasts for the four arrays and the three models the plugin blends, against what the panels made, with each model scaled on the 45 days before as the plugin does. Nothing wrote to the inverter or the live server. `tools/shade_mask.py backtest` repeats tests 2 and 3 with the code that ships.

**1. The hours, 127 days from 14 August to 20 December 2026.** This is the direct test of a shade map: is the sun in the forecast at the hours it is on the panels? With each day's forecast scaled to what the meter says was made, the energy put in the wrong hour, kWh a day:

| | All | Aug | Sep | Oct | Nov | Dec |
|---|---|---|---|---|---|---|
| As the plugin ran | 2.15 | 3.97 | 3.76 | 1.99 | 0.69 | 0.36 |
| With the grid | 1.83 | 3.75 | 3.18 | 1.50 | 0.54 | 0.35 |
| With a grid from the other half of the days | 1.86 | 3.77 | 3.21 | 1.56 | 0.56 | 0.35 |

The gain is 0.32 kWh a day (95% range 0.17 to 0.49), and 0.30 (0.15 to 0.46) with a grid that had not seen the day. It is better in every month, though December's gain is next to nothing, and on 82 of the 127 days. The table first published here said 2.32 and 2.01. It was worked from the string readings, a few of which are impossible (up to 220 kW), and not from the meter.

The share of the day's solar that had arrived by a given hour (GMT), on the 22 October days and 17 November days with every hour on the meter:

| | Oct by 10am | Oct by 11am | Nov by 10am | Nov by 11am |
|---|---|---|---|---|
| What the panels gave | 20% | 35% | 14% | 31% |
| As the plugin ran | 27% | 42% | 19% | 37% |
| With the grid | 22% | 36% | 15% | 33% |

That matters to the tracking factor, which compares the solar so far with the forecast so far and scales the rest of the day. [The time-of-day note](solar-time-of-day.md) records that the shaded mornings made it read low and took about 2 kWh off "solar still to come" on autumn mornings. On days when nothing had been held back by then, solar so far over forecast so far at 10am GMT went from 0.77 to 0.90 in October and from 0.73 to 0.85 in November, where 1.00 is right; at 9am in November it went from 0.55 to 0.71. December's mornings are too small to say much: 0.87 became 1.01 at 10am, on a few tenths of a kWh. What that is worth in the daytime manager's own decisions has since been replayed, and it is very little: see "The daytime manager, replayed" in the same note.

**2. The day's total, 129 days from 14 August to 20 December 2026.** Mean error of the day-ahead figure, kWh a day:

| | All | Aug | Sep | Oct | Nov | Dec |
|---|---|---|---|---|---|---|
| As the plugin ran | 2.55 | 4.81 | 3.96 | 1.77 | 1.57 | 1.07 |
| With the grid | 2.57 | 4.72 | 4.43 | 1.81 | 1.39 | 0.79 |
| With the grid, sky above it called clear | 2.77 | 5.08 | 5.01 | 1.86 | 1.39 | 0.79 |

Level overall. Better in November and December, where the shade is deepest: over those 50 days the error fell from 1.37 to 1.15 kWh and the grid was nearer on 34 of them. They are days the grid was built from, which flatters it: on days it was not built from (test 3) the fall is from 1.37 to 1.23. The meter also reads short on a day when the inverter turned sun away, 36 of the 129. With those days counted as "at least this much", the whole record is 2.34 as the plugin ran and 2.39 with the grid, which is level again (95% range 0.14 better to 0.26 worse). On the 22 of those days forecast at 6 kWh or more, which are the clear ones, the forecast had been 1.5 kWh too high on average and is now 1.1 too high. Some of those days, as forecast then, with the grid, and as made: 12 November 14.7, 13.1, 11.7; 16 November 13.7, 11.9, 11.1; 21 November 10.7, 9.3, 8.3; 2 December 7.6, 6.5, 5.8; 3 December 7.0, 6.0, 5.1.

Worse in September, by 0.47 kWh a day on days that made about 29. The cause is not the shade, which the hours test shows is real in September too. It is the scaling, and the figure first given here for it was wrong: see "Bright days and dull days" below.

**3. Has it measured the house, or the weather?** A grid built from the odd days of the year and scored on the even days, and the reverse:

| | As the plugin ran | With the other half's grid |
|---|---|---|
| Even days, all | 2.38 | 2.50 |
| Even days, November and December | 1.42 and 0.99 | 1.27 and 0.77 |
| Odd days, all | 2.71 | 2.69 |
| Odd days, November and December | 1.71 and 1.15 | 1.62 and 1.03 |

A grid from half the days is thinner than the one that ships, so this is a harder test than the grid will meet. It says the winter gain in the day's total is real on both halves and smaller than table 2 suggests, and that over the whole record the total is level at best.

## Keeping the two scales apart

A day's forecast made with the grid is smaller than the same day's made without. The plugin scales each model on its own record of forecast against actual, so a scale learnt on one must never be applied to the other. Everything made with a grid carries its mark:

- each record in `openmeteo_model_records.json` and `openmeteo_accuracy_records.json` (`"shade": 1`), the morning baseline and the evening's day-ahead figure that become those records, the three caches, and the forecast itself (`shadeMask`);
- only records on the scale in use set a model's scale or a bias band (`_on_this_scale`), and a cache on the other scale is not served;
- on the first forecast after the grid arrives, no model has a record on the new scale, so the plugin fetches the last 60 days from the archive, shades them, and starts each scale from that. A day already graded keeps its place and its actual, and takes the archive's figures on the new scale. The same happens in reverse if the grid is switched off.

The bias bands stand in when the blend cannot run, and the overall factor scales the days after tomorrow. Neither has a record on the new scale at first, and in winter they would wait weeks for one, because a day counts only if it was forecast at 10 kWh or more. Left at 1.0 they would hand on the shaded figure as if it needed no scaling, which reads low. So until three days on the new scale have been graded, they take the mean of the models' own scales, which the archive gives from the first fetch.

Two things outside the forecast were measured on open-sky kWh and stay on it. The bank-first threshold (40 kWh, `SOLAR_OVERFLOW_BANK_FIRST_MAX_KWH`) asks whether today's raw forecast is big enough to fill the export limit, and the day's forecast kept in `daily_history.json` is the figure that was classified. The forecast now carries today's open-sky total beside the shaded one (`openSkyTodayKwh`), and both read that. In March the two differ by about a fifth.

The evening figure for tomorrow, which is graded at midnight, is taken again if the one held was made on the other scale. Without that, the day after the grid arrived would be graded as an open-sky day and never count.

A reply that lacks the direct beam or the diffuse light cannot be shaded, and is treated as a failed fetch. One sunny hour without them is a gap, as an hour with no figure at all is. Neither is passed on unshaded with the shaded mark on it.

`intraday_pv_tracking.json`, the hourly record of forecast against actual, carries no mark. Its rows from before 5.153.0 was installed (21 December 2026) are on the open-sky scale, so leave them out of any test of the forecast with the grid in it.

The table of hourly factors under **Show Solar Time-of-Day Table** is learnt from the last 28 days of the hourly record, so for four weeks after the grid arrives it is learnt from a mixture. It is shown and not applied, so nothing acts on it.

## Switching it off, and other houses

`solar_shade.APPLY_SHADE_MASK = False` puts the forecast back on the open-sky scale at the next restart, and the records made without the grid are used again. That is the way back. Installing an older version instead is not clean: the first fetch with the grid rewrites the model records on the new scale, and a version that does not know the mark would read them as open-sky. Anyone who does that should restore `openmeteo_model_records.json`, `openmeteo_accuracy_records.json`, `morning_baseline.json` and `openmeteo_day_ahead.json` from copies taken before the grid was first used.

The grid in the bundle is my house's. If the arrays in the settings do not have the tilt and bearing it was measured at, the plugin says once that it is not using it and forecasts for an open sky, exactly as before 5.153.0. `tools/shade_mask.py` will build a grid for any Sigenergy inverter whose string powers SQL Logger has kept; it needs the arrays in `openmeteo_forecast.ARRAYS` and the string order at the top of the tool set to match, and the export limit on its command line.

## Bright days and dull days

Added with 5.153.1, which changed nothing in the forecast. It corrects a figure and records what was tried.

5.153.0's notes said the forecast was about 5 kWh too low on September's sunniest third of days, and called that a separate piece of work. The figure was wrong in the way it was taken. The days were picked by what they made, and the sunniest days by outcome are short of any forecast, because a day gets into that group by beating it. Picked by what the forecast said, the same third of September was 2.3 kWh low without the grid and 3.5 kWh low with it.

Over all 129 days, with the grid and one scale for each model, as the plugin runs:

| Days the forecast put at | Days | Forecast against the day | Average error |
|---|---|---|---|
| 17 kWh or more | 60 | 1.6 kWh low (95% range 0.4 to 2.9) | 4.03 |
| 5 to 17 kWh | 42 | 1.1 kWh high | 1.73 |
| under 5 kWh | 27 | level | 0.63 |

So the real lean on a bright day is about 1.6 kWh in 30, not 5. Before any scaling the mean of the three models is level on those days, so it is the scaling that pulls them down, and it does so because it runs behind the season. Each model's scale is worked out from its last 45 days. The scale that would have been right rose through the autumn, from 0.95 in August to 1.02 in September and 1.05 in October, and the one in force was 0.92, 0.95 and 1.01: in September it was still being set by August.

This note first blamed the duller days in the window for that (5.153.1), and they are not the cause. The duller and the brighter half of a window ask for nearly the same scale, and which of them asks for more changes from month to month (0.97 and 0.89 in August, 0.94 and 0.95 in September, 0.99 and 1.02 in October).

Ways of scaling that were tried against this, each run as the plugin runs, on earlier days only. One scale on 45 days, as now, gives an average error of 2.57 kWh a day.

| Tried | Average error | Why it was not adopted |
|---|---|---|
| A scale for each model's duller days and one for its brighter days | 2.51 | The whole gain was the 18 August days. Over the other 111 the change was nil. In a falling season no day reached the brighter scale, so that half was never tested, and which half reads higher swaps between August and November. |
| One scale on the last 30 days | 2.48 | No worse in any month but August. With a grid built from the other half of the days, 2.51 against 2.60 (95% range 0.20 better to level). Left alone: about ten ways were tried on one autumn, and the best of ten will look good by chance. |
| One scale on 60 or 90 days | 2.61, 2.68 | Worse. |
| A scale for direct beam and another for diffuse light | 2.65 | Worse, and the two scales swap from month to month and from model to model. |
| The same, pulled toward the single scale | 2.60 to 2.62 | Worse. |
| An offset and a slope | 2.71 | Worse. |
| The median of the daily ratios | 2.59 | No better. |
| Scaling only on days the inverter was not holding back | September 4.29 to 5.10 | Worse. Held-back days are not the cause. |
| No scaling at all, the plain mean of the three models | 2.38 | The best on this record, and not because the grid was fitted to the same days: with a grid built from the other half it is 2.43 against 2.60. Left alone because the gain could still be nothing (95% range 0.48 better to 0.10 worse), and because it is worse in November (1.51 against 1.44) and December (1.06 against 0.91), when it reads 1.1 and 0.7 kWh too high. |

These errors are against the meter, which reads short on a day when the inverter turned sun away, and so favours a way that forecasts less. Counted as "at least this much" on those 36 days, the 45-day scale is out by 2.39 kWh a day, the 30-day one by 2.30 and no scaling by 2.00 (0.39 nearer than now, 95% range 0.08 to 0.77). Leaving the held-back days out altogether is no cure: what is left are the dull ones. Where nearly every day is held back the two ways of counting disagree and nothing is settled: on 11 May to 12 August 2026 the 30-day scale is 0.16 nearer by the meter and 0.14 further out as a floor, and no scaling is 1.28 further out and 0.73 nearer.

Nothing here is good enough to change how a live forecast is scaled on the strength of one autumn. The shorter window, and whether the models still need scaling at all with the grid in, will be tested again on 6 May 2027, on February to April. The rule for a change was fixed on 22 December 2026: at least 0.10 kWh a day nearer the meter, clear of chance, more than 0.20 worse in no month, and ahead too with held-back days counted as "at least this much" and on the plugin's own record of its forecasts. `tools/shade_mask.py backtest` now prints the lean by what the forecast said, so the days cannot be picked by outcome again.

## The build tool, mended

Faults in `tools/shade_mask.py` came to light on 22 December 2026, while the rebuilds were being planned. Version 1.5 has them mended, with tests in `tests/tools/`.

- It took the daily 4pm to 7pm battery sale for the inverter holding the panels back, because the export is at its limit. The sale runs in the mode that uses the panels first and makes up the rest from the battery, so the panels run free. That threw away about 6,200 minutes with the sun low in the west, which is why most of that sky was filled in and not measured.
- Two of the inverter's modes do switch the panels off: selling from the battery first, and charging from the grid first. Those spells are read from the event log and left out. A listed clear day also drops any minute darker than its own sky would leave a roof in full shade.
- One impossible string reading lost the whole day. Now it loses the minutes within five of it.
- At high sun, a cell that two differently facing arrays both read as less than lit is cloud or the inverter. It used to need both under 70% of the beam. Now it needs both under 85%.

A grid built again from the same days has 1,345 measured cells against 1,208, and the cells both hold differ by 0.01 on average. Most of the new ones are that western sky, where the filled-in figures had let too little sun through (on the West array with the sun under 20 degrees up, 68% of the beam where the measured cells say 88%). On the 127 days above, each scored with a grid from the other half, the two are level: the energy in the wrong hour is the same (95% range 0.02 kWh a day less to 0.01 more) and so is the day's total. That is no reason to change a live forecast, so the grid that shipped stays in until the May rebuild, which will use the mended tool.

## Last spring and summer

Each string has been on record only since 13 August 2026, but the solar total goes back to 26 March, so any grid can be scored on last spring even though none can be built from it. The grid carries the shade it saw upward to a sun it never saw. On a clear day in May that takes about 6 kWh off the South array.

On the real day-ahead forecasts of 6 April to 12 August 2026, 129 days no grid has seen, it did neither harm nor good: against open sky the energy in the wrong hour is 0.02 kWh a day more (95% range 0.13 less to 0.15 more), and the day's total 0.02 further out (0.18 nearer to 0.22 further). Four softer versions were tried on the same days. The best, with all the higher morning shade at half strength, put 0.15 kWh a day less in the wrong hour and left the total level. None went in: four tries on one season prove little, that one would undo what the strings did measure from August to October, and the May rebuild will measure the sky in question.

The same record hints at a tree. On the sun paths that April shares with late August, the four arrays together made more in spring on every patch of morning sky with enough days, by 10% to 26% depending on how strictly clear minutes are picked. The afternoons went from 5% less to 10% more, and colder, clearer spring air can explain that much on its own. Only string readings from the spring of 2027 can settle it.

## The limits of this evidence

- The archive holds day-ahead forecasts. The plugin plans from forecasts fetched the same day, which are a little better, so the sizes above are a guide and not a promise.
- 129 days is one autumn. The grid has not been tested on a spring or a summer, and from the end of April to mid-August the sun is higher than anything it has seen.
- The spring sun retraces the autumn's path, so February to April should behave as October back to August did: better hours, and a day's total that is level or a little worse on sunny days.
- The clear-sky model used to measure the cells is a simple one. Its errors go into the cells, and the plugin's scaling then takes out what is the same every day.
- Trees were in leaf for the first half of the record and bare for the second, and one grid covers both. The sun took different paths in the two halves, so they cannot be told apart yet. In spring it takes the autumn's path again with the trees bare, and the May rebuild will compare the two. If a tree shows, it will build one grid for each half of the year.
- The Ecowitt station's own solar sensor is shaded in winter too (20 to 90 W/m2 at clear middays in November), so it cannot stand in as a check.
