# Sigenergy Manager for Indigo

**Runs a Sigenergy solar battery from Indigo, so the house buys as little from the grid as it can.**

**Version:** 5.150.26 | **Author:** CliveS & Claude | **Needs:** Indigo 2025.2 or later and a Sigenergy inverter

**[Read the full guide](https://highsteads.github.io/SigenEnergyManager/)** — setting up, how it decides what the battery does, and what to do when something goes wrong.

---

## What it does

This plugin lets [Indigo](https://www.indigodomo.com) run a Sigenergy solar and battery system. It reads the inverter over your home network every few seconds, and once a minute it decides what the battery should do next, with one aim above the rest: buy as little from the grid as it can.

- **Works out every minute whether the battery will last until the sun comes back,** from the battery's level, a solar forecast for your own roof, and what your house really uses at each time of day, which it learns for itself.
- **Charges from the grid only when it has to,** in the cheapest hours your Octopus tariff offers — Tracker, Flexible, Go, Intelligent Go, Flux, Intelligent Flux or Agile, which it reads from your Octopus account.
- **Keeps a reserve in the battery overnight** for a power cut, higher in the winter than the summer.
- **Sells spare solar in the day** without letting the battery miss its target, and on a smaller day waits until the battery is nearly full before it sells anything.
- **Makes room in the battery overnight** before a very sunny day, so the morning sun is not wasted.
- **On Octopus Flux,** can fill the battery in the cheap 2am to 5am window with what the house will need, and sell what is truly spare between 4pm and 7pm.
- **Watches for power cuts and storm warnings,** tells you by Pushover and email when the power goes and comes back, and keeps more in the battery while a Met Office warning covers your house.
- **Takes part in Octopus Saving Sessions** if you want it to — joining Power Downs, selling from the battery during them, booking your Weekend Happy Hours, filling the battery with the free electricity, and checking Octopus pay back what they owe.
- **Runs Axle events** if you are signed up with Axle, and keeps a record of what each one paid.

I run it on my own house, with 14.25 kWp of solar in four arrays, a 10 kW Sigenergy inverter and 35.04 kWh of battery, on Octopus Flux.

## What it works with

| You need | For |
|---|---|
| **A Sigenergy inverter** with its local network connection switched on — Sigenergy's setting is **ModBus TCP Server Enable** | Everything |
| **Your roof's latitude and longitude** | The solar forecast, which comes free from [Open-Meteo](https://open-meteo.com) |
| **An Octopus Energy account and API key** | Knowing your tariff and prices, and the costs |
| The **Pushover** plugin for Indigo | Optional — alerts on your phone |
| An **Email+** mail account in Indigo | Optional — power-cut emails |
| An **Axle** account | Optional — Axle events |

My [Dashboards plugin](https://github.com/Highsteads/Dashboards) reads this plugin's figures for its Energy and Cost pages.

## Installing

1. Go to the [Releases page](https://github.com/Highsteads/SigenEnergyManager/releases/latest) and download `SigenEnergyManager.indigoPlugin.zip`
2. Unzip the downloaded file — you will get `SigenEnergyManager.indigoPlugin`
3. Double-click `SigenEnergyManager.indigoPlugin` — Indigo will install it automatically

## Setting it up

1. Open **Plugins → Sigenergy Manager → Configure** and fill in **Inverter IP address** — the four numbers, such as `192.168.1.49`, that your router shows for the inverter — and **Site latitude** and **Site longitude**.
2. Fill in **Battery capacity**, **Inverter max charge power**, and your Octopus details under **OCTOPUS ENERGY**. If you sell to the grid, tick **Enable grid export** and set **DNO export limit**. Click **Save**.
3. Create a **New Device** of type **Sigenergy Manager** for each of **Sigenergy Inverter**, **Battery Manager**, **Solar Forecast** and **Tariff Monitor**, and **Axle VPP Monitor** if you use Axle.
4. Choose **Plugins → Sigenergy Manager → Run Self-Test (Check All Subsystems)**. The Event Log should say each part works.

The [full guide](https://highsteads.github.io/SigenEnergyManager/) goes through each step, explains every setting, and covers what to do if something does not work.

## What's new

**5.150.26 (6 December 2026)** - Deep review, closing fixes from the last audit. A Happy Hour refusal from Octopus is now given up at once whatever code it comes under, and only a fault where Octopus never answered is retried without limit. After an Axle event whose export could not be measured, the device's "last event" figures stay on the last event that was measured, so the date and the figure always belong to the same event. The inverter device has a new state, **Daily Figures Date**, that says which day its six daily totals belong to, so a morning report can tell yesterday's totals from today's after a night when the inverter could not be read. A status page request no longer waits on the main loop to start its background refresh.

**5.150.25 (6 December 2026)** - Deep review, last batch: the points the audits of the earlier batches raised. A day that cannot be priced no longer drops out of the week, month and year totals: its export income and standing charge are kept and only its import cost is shown as unknown, and where it can be, the day is priced on the tariff the house was on that date. A day figure with no reading yet, after a night when the inverter could not be read over midnight, now shows as "not known yet" and is no longer used as nought. A passing network fault no longer gives up a Happy Hour slot. An Axle window that Axle marks as opted out after it has started is stood down on the next poll. The export comparison on the status page is answered from memory and refreshed in the background. Dashboard faults now reach the event log, where they had been going nowhere.

**5.150.24 (6 December 2026)** - Deep review, sixth batch: settings, the dashboard, time zones and tidying. A phone message that could not be sent is now sent late with the day it was written, or dropped once it is out of date, and two free-hour notes no longer replace each other. A storm feed that hangs can no longer hold the manager up, and a restart keeps what the devices already knew. The status page says when it has failed where it used to send an empty answer, and never waits on Octopus. Every day and half hour is worked out on London time whatever zone the Mac is set to, on clock-change nights too. A blank or broken export limit falls back to 4 kW and says so. The menu item for the charge target comparison is now **Show Charge Target / Agile Shadow Comparison**, and **Open Dashboards** opens the hub with no key in the address. Once a day the log says how long the manager's passes took.

**5.150.23 (6 December 2026)** - Deep review, fifth batch: Octopus, Axle and money. A day whose price is not known is now left out of a total and shown as unknown, where it used to count as costing nothing. A past moment is priced on the tariff the house was on that day, and the export price is read at the minute. An Axle window nobody will start is stood down, the next window is picked up on the same poll, and only a sign-in link for this house's own Axle site is used. Days away from home are marked and left out of the usage profile. The overnight fallback charge now carries what the house will use before sunrise, so it reaches its level in one go and no longer creeps up tick by tick. A raised charge limit left on the inverter after a pause is now always put back.

**5.150.22 (6 December 2026)** - Deep review, fourth batch: messages, events and menus. A Pushover that could not be sent is now kept and tried again every half hour for a day, where a once-only message such as a Happy Hour note used to be lost. The power cut, storm and Axle shortfall alerts are rewritten as plain sentences that say what happened and what it means. A Saving Session that was full is no longer refused for good, and is announced once it is joined. The Export Stopped event now fires whatever stopped the export. A force action from the menu that fails says so and lets the Flux controller back in. A part of the main loop that mends itself now says so, with how many more times it failed.

**5.150.21 (6 December 2026)** - Deep review, third batch: a reading the plugin could not take is no longer treated as zero. One missed inverter reading no longer ends a running Flux sale, an Axle pre-charge no longer reads an unknown battery level as empty, and a forecast that does not cover today is no longer read as a dark day. The energy held under the reserve is no longer counted as available for tomorrow, a day's total can never be the size of the inverter's lifetime counter, and the status page shows a dash where it has no reading. A silent inverter can no longer hold the plugin for forty seconds, a busy reply is no longer taken for a missing register, and a scheduled import that will not start is tried again and then said plainly. After midnight the reason line says "today" where it used to say "tomorrow".

**5.150.20 (6 December 2026)** - Deep review, second batch: the manager's main loop and its background work. One part of the loop failing no longer stops the rest, a failing part is retried after a short wait and logged sparingly, and a fault in the Flux supervisor is no longer treated as someone else taking control. The daily history file can no longer lose a day when two parts of the plugin write it at once, the midnight roll-over no longer waits on Octopus, and the half-hourly record keeps its place across a restart and never invents a row from a missing battery reading. Start-up and shutdown steps now fail one at a time, each with its own message.

**5.150.19 (6 December 2026)** - Six fixes from a full review of the plugin. Between midnight and dawn the fallback charge is now sized against today's sun and today's need, where it used to look a day too far ahead. When the solar forecast is unavailable the plugin no longer treats that as a day with no sun: it uses the last week's average sun, or holds off buying for tomorrow when it has fewer than four days to go on. Pausing the manager now checks that the inverter really went back to Self Consumption, and keeps trying until it has. A Flux peak sale that has restarted stops at 0.5 kWh spare again, where it had been stopping at 1 kWh after the first stop of the evening. If the Octopus account lookup fails, the backup lookup now picks the import tariff for this meter and never the export one. And the settings dialog refuses numbers that cannot be right, such as an efficiency of 0.94 where 94 is meant.

Every version is listed in the [version history](https://highsteads.github.io/SigenEnergyManager/changelog.html).

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
