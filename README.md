# Sigenergy Manager for Indigo

**Runs a Sigenergy solar battery from Indigo, so the house buys as little from the grid as it can.**

**Version:** 5.153.0 | **Author:** CliveS & Claude | **Needs:** Indigo 2025.2 or later and a Sigenergy inverter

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
- **Names the inverter's alarms in plain English,** such as "inverter too hot", with a trigger when one is raised and another when all have cleared, and a Pushover for each if you want one.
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

**5.153.0 (21 December 2026)** - The solar forecast now knows what shades each array. A weather forecast assumes an open sky, and until now the plugin allowed for shade with one figure per array, the same for every hour of the year. At my house in December the South array is in shade before about 10am, again from about 1:30pm and partly at midday, and on a clear day it gets well under half the direct sun the forecast assumed. The plugin now carries a map for each array of how much direct sun gets through from each part of the sky, measured from the inverter's own record of what each string made between August and December, and takes the shaded part off each hour's forecast. A dull day is hardly changed, because there is no direct sun to block. What it does best is put the day's solar in the right hours. Tested on 127 past days, the forecast had put 2.3 kWh a day in the wrong hour and now puts 2.0, better in every month, and the share of the day's sun it expects by mid-morning now matches what the panels give (in October, 21% by 10am where it had said 25%). Clear winter days come nearer too: over November and December the day-ahead forecast was out by 1.37 kWh a day and is now out by 1.15. The day's total over the whole autumn is no better (2.55 kWh a day against 2.57), and September's was a little worse, because the forecast was already too low on sunny autumn days and a shade map lowers sunny days. On the first forecast after the update the plugin fetches the last 60 days of past forecasts and works out its scaling again with the shade in. The map is my house's: if your arrays are not the ones it was measured for, the plugin says once that it is leaving the map out and forecasts as before. It has not yet seen the high summer sun, and will be measured again at the end of May and after midsummer.

**5.152.5 (20 December 2026)** - After the server restarted on 20 December, the plugin's first look at Octopus came before the network was up and failed. It took the blank answer as a tariff it did not recognise, held the battery's overnight charge, sent "Battery import held tonight", and did not look again for half an hour. Now a failed first look is tried again after one minute, then two, four, eight and sixteen, before going back to every half hour, and the battery waits up to five minutes for an answer before it decides anything. If Octopus still cannot be reached after that, the message now says the tariff has not been read yet, and to check the Octopus connection.

**5.152.4 (15 December 2026)** - When the Met Office page could be read but MeteoAlarm could not, the log said the two sources disagreed, which was wrong: one of them had simply not answered. It now says once that MeteoAlarm could not be read and that the Met Office level is used alone. It warns only if MeteoAlarm stays unreadable for six checks in a row. A real disagreement, with both sources answering, still warns as before.

**5.152.3 (15 December 2026)** - A warning that one pass of the plugin had taken more than 30 seconds came up about twenty times a day while it was charging or selling. Setting the inverter and reading each setting back takes that long, so nothing was wrong. It now warns only when a pass takes more than a minute, and the daily summary still counts the slower ones.

**5.152.2 (13 December 2026)** - A free hour the plugin booked and you then moved or cancelled in the Octopus app was still treated as booked, so the battery would have charged from the grid in the old hour at the normal price. The plugin now goes by Octopus's own list, and books nothing more on a day you have changed. A slot cancelled outright within the first hour or so after booking can still slip through.

**5.152.1 (13 December 2026)** - The plugin now saves the free hours you have booked, as Octopus lists them, to a file called `booked_free_hours.json` in its data folder, so other scripts can read the true times. A slot you move in the Octopus app is taken from Octopus, not from what the plugin first booked.

**5.152.0 (10 December 2026)** - Two things. The plugin now publishes its plan: what the battery will do over the next 24 hours, half hour by half hour, and why. **Show the Plan Ahead** in the plugin's menu writes it to the Event Log in sentences. The **Battery Manager** device has four new states for triggers and control pages (**Plan Ahead**, **Plan: Battery Full At**, **Plan: Battery Lowest At** and **Plan: Battery Lowest (%)**), and other software can read the whole plan at `/api/plan` on the plugin's web page or in `forward_plan.json` in its data folder. The plan comes from the same planner that runs the 2am charge and the 4pm sale, asked about each half hour in turn, so it is that planner's own answer and not a second opinion. It is for Flux only, it is redone every five minutes, and it says what it leaves out. The solar forecast's hours are also now in the right place. Open-Meteo stamps each hourly figure with the end of its hour and the plugin had read it as the start, so every forecast hour sat one hour late, and the solar still to come today read two to three kWh too high on an average day. Tested on 100 days of records, the correction cut the energy the forecast put in the wrong hour from 9.2 to 7.6 kWh a day; replayed on 30 days, the 2am charge target came out about a point nearer the right answer and the 4pm sale stopped selling about half a kWh too much. The day's total forecast does not change. One check changed with it: before filling the battery to 100% the plugin makes sure no sun left in the day could be wasted, and a morning running behind its forecast no longer counts as proof that the afternoon is safe. The plugin also learns which hours of the day give more or less than forecast at your house and shows them under **Show Solar Time-of-Day Table**, but does not use them yet, because the same replay showed no gain.

**5.151.1 (10 December 2026)** - The plugin now warns you when Axle pay for 0.1 kWh more or less than it measured, where before the gap had to be a whole 1 kWh. Payments from the house meter have all matched within 0.02 kWh, and the short ones, paid from the inverter's readings, were 0.13 to 0.2 kWh out, so they passed without a word. Expect one warning each for 3 and 5 December after updating.

**5.151.0 (7 December 2026)** - The inverter's alarms now have names. The plugin reads all twelve of the inverter's and the plant's alarm registers, where it used to read one, and names each alarm in plain English from Sigenergy's own Modbus document, such as "inverter too hot" or "lost contact with the meter". An alarm the document does not list is shown as "unknown alarm bit N" rather than left out. The **Sigenergy Inverter** device has three new states: **Alarms**, which names every alarm standing or reads "No alarms", **Alarms Since**, which says when the present set of alarms began, and **Alarm Registers**, the raw register values for a support query. Two new triggers, **Inverter Alarm Raised** and **Inverter Alarms All Clear**, run when an alarm appears and when the last one clears. A new setting, **Notify on inverter alarms**, ticked to start with, sends one Pushover naming the alarm and another once every alarm has been clear for ten minutes. An alarm that comes back after ten minutes clear is told again, even while another alarm stands, and one that flickers inside ten minutes is not. An alarm raised in quiet hours, or while a message could not be sent, is told as soon as a message can go, with when it was raised and when it cleared, even if it has cleared since. A grid power cut is left to the power-cut alert, and so are the grid alarms it causes (grid voltage or frequency out of range, a grid phase missing) when they first appear during the cut or in the ten minutes after it: they show in the **Alarms** state but send no message and fire no trigger, and a spell made only of them has no all-clear message and no **Inverter Alarms All Clear** trigger. The cut's own alarm still fires **Inverter Alarm Raised**. **Inverter Alarms All Clear** runs when every alarm has cleared after **Inverter Alarm Raised** ran (or a message about an alarm went), whatever order the alarms cleared in. The two nearly always pair up: **Inverter Alarms All Clear** can run on its own when a grid alarm that was kept quiet is released after the power-cut state has lasted over two days. The all-clear message goes only after a message about an alarm. A grid alarm already standing before the cut is treated as usual, and so is every grid alarm if the power-cut state has lasted over two days. Battery thermal runaway and an arc fault go at high priority, through quiet hours. The plugin only reports alarms: it does not act on them, and nothing it does to the battery has changed. If one alarm register stops answering, the others carry on and **Alarms** says which could not be read. A message about many alarms names the first two in its title, and a fire warning always comes first in its text.

**5.150.27 (6 December 2026)** - Two last fixes from the final audit. An error from Octopus that reads both as a Happy Hour refusal and as a passing fault, such as "connection closed", is no longer believed at first sight: it is tried three times before the slot is given up, while a plain refusal is still given up at once. And on the first reading after midnight the inverter device's **Daily Figures Date** no longer moves to the new day while one of the six totals is still yesterday's.

**5.150.26 (6 December 2026)** - Deep review, closing fixes from the last audit. A Happy Hour refusal from Octopus is now given up at once whatever code it comes under, and a fault on the way is retried and never counted as a refusal. After an Axle event whose export could not be measured, the device's "last event" figures stay on the last event that was measured, so the date and the figure always belong to the same event. The inverter device has a new state, **Daily Figures Date**, that says which day its six daily totals belong to, so a morning report can tell yesterday's totals from today's after a night when the inverter could not be read. A status page request no longer waits on the main loop to start its background refresh.

**5.150.25 (6 December 2026)** - Deep review, last batch: the points the audits of the earlier batches raised. A day that cannot be priced no longer drops out of the week, month and year totals: its export income and standing charge are kept and only its import cost is shown as unknown, and where it can be, the day is priced on the tariff the house was on that date. A day figure with no reading yet, after a night when the inverter could not be read over midnight, now shows as "not known yet" and is no longer used as nought. A passing network fault no longer gives up a Happy Hour slot. An Axle window that Axle marks as opted out after it has started is stood down on the next poll. The export comparison on the status page is answered from memory and refreshed in the background. Dashboard faults now reach the event log, where they had been going nowhere.

**5.150.24 (6 December 2026)** - Deep review, sixth batch: settings, the dashboard, time zones and tidying. A phone message that could not be sent is now sent late with the day it was written, or dropped once it is out of date, and two free-hour notes no longer replace each other. A storm feed that hangs can no longer hold the manager up, and a restart keeps what the devices already knew. The status page says when it has failed where it used to send an empty answer, and never waits on Octopus. Every day and half hour is worked out on London time whatever zone the Mac is set to, on clock-change nights too. A blank or broken export limit falls back to 4 kW and says so. The menu item for the charge target comparison is now **Show Charge Target / Agile Shadow Comparison**, and **Open Dashboards** opens the hub with no key in the address. Once a day the log says how long the manager's passes took.

**5.150.23 (6 December 2026)** - Deep review, fifth batch: Octopus, Axle and money. A day whose price is not known is now left out of a total and shown as unknown, where it used to count as costing nothing. A past moment is priced on the tariff the house was on that day, and the export price is read at the minute. An Axle window nobody will start is stood down, the next window is picked up on the same poll, and only a sign-in link for this house's own Axle site is used. Days away from home are marked and left out of the usage profile. The overnight fallback charge now carries what the house will use before sunrise, so it reaches its level in one go and no longer creeps up tick by tick. A raised charge limit left on the inverter after a pause is now always put back.

**5.150.22 (6 December 2026)** - Deep review, fourth batch: messages, events and menus. A Pushover that could not be sent is now kept and tried again every half hour for a day, where a once-only message such as a Happy Hour note used to be lost. The power cut, storm and Axle shortfall alerts are rewritten as plain sentences that say what happened and what it means. A Saving Session that was full is no longer refused for good, and is announced once it is joined. The Export Stopped event now fires whatever stopped the export. A force action from the menu that fails says so and lets the Flux controller back in. A part of the main loop that mends itself now says so, with how many more times it failed.

Every version is listed in the [version history](https://highsteads.github.io/SigenEnergyManager/changelog.html).

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
