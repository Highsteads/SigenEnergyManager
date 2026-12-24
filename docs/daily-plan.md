---
title: The daily plan
parent: How it works
nav_order: 1
---

# The daily plan

## Reading the inverter

Every 10 seconds the plugin reads the inverter over your home network — the battery level, the solar, the grid, the house, and the day's totals — and brings the **Sigenergy Inverter** device up to date. You can make this slower in the settings.

## Deciding, once a minute

Once a minute the plugin works out what the battery should do. It asks two questions.

**Will the battery last until the sun comes back?** It starts from what is in the battery now, adds the solar still to come today, takes away what the house will use between now and dawn, and so arrives at how much will be left at dawn. Dawn here means the first hour the solar forecast expects the panels to make a useful amount, and never later than noon, so that a very dull day still counts as a day.

**Will tomorrow need the grid?** It then adds tomorrow's solar forecast to what will be left at dawn, and sets that against what the house uses in a day. If the two come up short, the plugin plans to buy the difference from the grid, in the cheapest hours your tariff offers. If there is plenty, it can sell some.

It then goes through its choices in order, and takes the first that applies:

1. **An event you have signed up to** — an Axle event, an Octopus Saving Session or a Weekend Happy Hour.
2. **The overnight reserve** — keeping enough in the battery for a power cut.
3. **Making room overnight** before a very sunny day.
4. **Charging from the grid** for tomorrow.
5. **Selling spare solar** in the day.
6. **Otherwise, running the house from the battery as normal**, which is where it spends most of its time.

The pages that follow explain each one.

## What your house uses

The plugin learns what your house uses in each half hour of the day, from the inverter's own readings over the last nine weeks, so the pattern follows the seasons and a change in the way you live works through in a few weeks. It also works out a separate daily total for Monday, Tuesday to Friday, Saturday and Sunday, because those days are rarely alike.

Each day also gets its own pattern through the day, because the days rarely run alike: here a Saturday's extra use comes in the late morning, a Sunday's in the afternoon with the roast and the week's wash, and a Monday's a little in the early evening. Tuesday to Friday are too alike to tell apart, so they share one pattern measured from all four. The plugin measures each from the last 18 weeks, keeps the day's total as it was, and only moves the use to the time of day it really happens. Until six whole days of one kind have been recorded, that day uses the everyday pattern.

Until it has learnt enough, it uses the four daily figures in its settings — **Weekday**, **Monday**, **Saturday** and **Sunday daily consumption**. If you change one of them by more than 1 kWh from its starting value, the plugin takes that as you meaning it, and uses your figure for that day instead of its own.

### Your Sunday routine

An average of 18 Sundays spreads a wash done on some of them thinly across the morning, so the plugin also takes the house's Sunday habits from its settings: **Washing and drying**, 9am to midday adding about 3.5 kWh, and **Roast dinner**, 1:30pm to 4pm adding about 2 kWh, to start with (measured here: the laundry Sundays drew 3 to 4 kWh over a weekday in the late morning, and the roast 1.5 to 3 kWh in the afternoon). In those hours the plan never assumes less than the everyday pattern plus that energy. Where the measured Sunday pattern is already higher, as it mostly is for the roast, it stands, so nothing is counted twice. The 2am charge then buys for the habits as well as the normal day, so a free Happy Hour at midday still fills the battery after a morning wash, and when the plugin books a Happy Hour it prefers the hours the habits fall in, because everything the house uses then is free too. Clear the hours to switch one off. Neither applies while the house is empty.

### When the house is empty

An empty house uses a small, steady amount through the day, with none of the usual morning and evening rises. If you tick **Use a separate profile when the house is empty** and name the Indigo variable your holiday schedules set, the plugin keeps a second pattern for the days the house is empty, and plans from that while the variable says `true`. The two patterns never mix, so a long trip does not skew the everyday one. If the variable is missing or cannot be read, the plugin treats the house as occupied.

## The solar forecast

Every 30 minutes the plugin fetches a forecast from [Open-Meteo](https://open-meteo.com) for each of your solar arrays, from its angle, the direction it faces and its size, which you describe in the settings.

No forecast is exact, so each night the plugin compares the day's forecast with what the panels really made, and corrects future forecasts by how far out they have been at your house — separately for dull, middling and bright days, because a forecast is often wrong in different ways on each. The **Solar Forecast** device shows the forecast as it came, the corrected one, and the correction.

During the day it also watches how the solar is doing against the forecast so far, which the **Battery Manager** shows as **Solar vs Forecast Today**, and scales the rest of the day's forecast to match, within limits, so a dull morning or a bright one changes the plan for the afternoon.

From 5.153.0 the forecast also knows what shades each array. A weather forecast assumes an open sky; a house has chimneys, trees and neighbours in it, and in winter, when the sun is low, they can take half the direct sun off an array on a clear day. The plugin carries a map for each array of how much sun gets through from each part of the sky, measured from the inverter's own record of what each string made, and takes the shaded part off each hour's forecast. A dull day loses almost nothing, because there is no direct sun to block. The map that comes with the plugin is my house's: if your arrays are not the ones it was measured for, the plugin says once that it is leaving it out and forecasts for an open sky. [The technical note](solar-shade.md) has the method and the figures.

The plugin also learns which hours of the day give more or less than the forecast at your house, from the last four weeks of your own generation — a shaded early morning, say, or panels that do better than expected around noon. **Show Solar Time-of-Day Table** in the plugin's menu shows what it has learnt. It does not change the forecast with it: when this was tested against past days it made the forecast's hours a little better and the charging and selling no better, so for now it is there to look at. [The technical note](solar-time-of-day.md) has the figures.

## The plan ahead

On Octopus Flux the plugin works out, every five minutes, what the battery will do over the next 24 hours, half hour by half hour: when it will charge, when it will sell, when it will hold, and how full it expects the battery to be at each step. It makes the plan with the same planner that runs the 2am charge and the 4pm sale, asked about each half hour in turn, so the plan is that planner's own answer and not a second opinion. It works in half hours, so a sale that ends at ten past the hour is shown ending on the half hour.

You can read it three ways:

- **Show the Plan Ahead** in the plugin's menu writes it to the Event Log in sentences, such as "From 2am to 5am tomorrow: charging from the grid at the cheap rate. The battery goes from 20% to 100%, buying about 33 kWh."
- The **Battery Manager** device has four states for triggers and control pages: **Plan Ahead**, a one-line summary; **Plan: Battery Full At** and **Plan: Battery Lowest At**, as times such as "5am tomorrow"; and **Plan: Battery Lowest (%)**. The lowest is the next low point, where the battery stops falling and starts to fill, which on most days is 2am.
- Other software can read the whole plan, every half hour of it, at `/api/plan` on the plugin's own web page, or from the file `forward_plan.json` in the plugin's data folder.

The plugin's own web page and the **Battery Manager** device show **Lasts until sunrise** and **Battery at sunrise**, and `/api/status` carries the same figures. They are read from this plan, so the charge planned for 2am is in them. Lasts until sunrise says Yes when the plan keeps the battery above its reserve all the way to the next sunrise, and No when it does not.

Octopus sends the next day's prices late in the morning. Until they arrive the plan carries on with today's, which on Flux are nearly always the same, and says from what time it is doing so. Only the plan does this. With neither the buying nor the selling prices out, the manager itself still waits for them before it charges or sells.

When there is no fresh plan, such as in the first minute or two after a restart, only the manager's own sum is left. That leaves out the 4pm to 7pm sale and tonight's charge, so until 7pm both rows say not known yet. From 7pm, with the sale over, the sum is used. If the battery would last with nothing bought, the page says Yes and gives the figure, noted as even without tonight's charge. If it would not, both rows still say not known yet, and the line underneath gives what would be left without the charge. A dash means the plugin has no forecast to go on. The two states on the device are blank until there is a plan again.

The plan is a forecast, and it says what it leaves out: the daytime manager's own moves outside the two Flux windows, such as selling ahead of a sunny afternoon; grid events and free hours that have not been announced; and tomorrow's prices where they differ from today's. While something else has the inverter — an Axle event, a free hour, a storm warning — the plan says so, and shows what the Flux controller does once that ends. After a power cut it knows when that is: the Flux controller sells nothing for four hours, so the plan shows no sale until they are up. A charge at the cheap rate still goes ahead. If the plugin cannot make a plan because the inverter has not been read, say, or the forecast is too old, it says why, and keeps the last good plan for up to half an hour. The same goes for a restart: the plugin reads its last plan back and shows it until it can make a new one, which takes a minute or two. With the Flux strategy switched off, or on any tariff but Flux, there is no plan.

## What today was worth

The plugin's figure for today and for yesterday starts with what the house would have paid with no panels and no battery, takes off what it did pay, and adds what it sold. It then counts what the battery holds that it did not hold at midnight (or takes off what it has lost), valued at the cheap rate with a little added for what is lost in charging. Without that, the 2am charge reads as money lost until the day has used it. If the battery level at midnight is not known, the figure is left blank. The week, month and year totals are money in and out only, as before: over many days the battery's ups and downs cancel out.

## Keeping the inverter right

The plugin takes over the inverter only when it needs to — to charge, to sell or to hold — and hands it back to run the house as normal afterwards. Each minute it also reads back the limits it has set on the inverter, and puts right any that have changed.

If the plugin cannot reach the inverter for more than a few readings, the **Battery Manager** shows **Modbus offline — holding**, and it makes no changes until the readings come back, so it never acts on old figures.

## Pausing

You can pause the plugin with the **Pause Battery Manager** action, or by setting the **sigen_manager_paused** variable to `true`. It hands the inverter back to run the house as normal, and then leaves it alone until you resume it — it still reads the inverter and keeps the devices up to date. A pause survives a restart of the plugin or of Indigo.
