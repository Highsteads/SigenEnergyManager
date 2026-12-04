# Sigenergy Manager for Indigo

**Runs a Sigenergy solar battery from Indigo, so the house buys as little from the grid as it can.**

**Version:** 5.150.4 | **Author:** CliveS & Claude | **Needs:** Indigo 2025.2 or later and a Sigenergy inverter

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

**5.150.4 (4 December 2026)** - The plugin no longer warns about an energy balance gap during a heavy charge. At 2am the inverter's grid-import counter updates a few minutes behind its battery-charge counter, so the balance check read about half a kilowatt-hour out for the whole charge and the warning came and went about every ten minutes, 130 times in 20 days. The balance check now waits while the battery or the grid is moving more than 2 kW, and carries on as before once power is quiet, so a genuinely wrong midnight figure is still caught. The house check is unchanged.

**5.150.3 (4 December 2026)** - The plugin no longer counts a battery that is selling to the grid as clipped solar, and a normal stop no longer logs a Flux fault. The bank-first record of minutes when export sat at the cap with the battery full counted every minute the battery was discharging, such as the Flux peak sale at 4pm or an Axle VPP export, because it only checked that the battery was not charging. It now needs the battery idle and the solar array itself supplying the export, so those minutes are left out. Separately, stopping or restarting the plugin while it was reading the inverter could log "[Flux] Supervisor raised" with a traceback and run the hand-back on the way out. A stop request now passes straight through that check, and through the other checks in the main loop that read or write the inverter, so a restart is quiet.

**5.150.2 (2 December 2026)** - Octopus has moved its price and account service to a new web address, api.oegb-kraken.energy. The old address had started refusing some requests with the message that it had changed. The plugin now uses the new address for everything it reads from Octopus. Nothing else changes.

**5.150.1 (30 November 2026)** - Housekeeping only: nothing changes in how the plugin works. The test files moved out of the plugin bundle into the repository's tests folder, so the bundle holds only what Indigo runs.

**5.150.0 (29 November 2026)** - The plugin now knows the house's Sunday routine. Two new settings, under SUNDAY ROUTINE in Configure, say when the washing and drying and the roast dinner usually happen and roughly what each adds: 9am to midday and 3.5 kWh, and 1:30pm to 4pm and 2 kWh, to start with. On a Sunday the plan never assumes less than the normal pattern plus that energy in those hours. The 2am charge therefore buys enough for a morning wash and the roast as well as the normal day, so a free Happy Hour at midday still leaves the battery full. On 29 November it stopped at 84%, and a wash before midday would have left the battery at about 54% when the free hour began, more than one hour at the 10 kW charge limit can put back. When it books a Happy Hour the plugin now prefers the hours the routine falls in, because everything the house uses during a free hour is free too. Whether to spend tokens at all still depends only on what the battery can take.

**5.149.0 (28 November 2026)** - The plugin now keeps a running record of what the house's own energy cost: grid energy at the price in force when it was used, battery energy at what charging the battery cost, and solar at nothing. It publishes two running totals in the Sigenergy variable folder, `house_energy_kwh_total` and `house_energy_cost_gbp_total`, and `battery_energy_cost_p`, what a kWh now in the battery cost. Appliance Monitor 1.13.0 uses the two totals to price a washing machine or dryer cycle at what its energy really cost, where it used to use the grid price at the end of the cycle. The record starts the first time this version runs, and the battery's contents at that moment are priced at the cheap rate of a time-of-use tariff, or the price in force on any other.

**5.148.1 (26 November 2026)** - Past days are now given their grid-only price too. 5.148.0 could only re-price a day its stored prices still reached, which is yesterday. The plugin now asks Octopus for the prices it published for each older day, ten days at each price refresh, newest first, so the week, month and year tables come right over the next few hours. A day from before the tariff began, or with no half-hour record, keeps the figure it had.

**5.148.0 (26 November 2026)** - The day's saving is now worked out against a grid-only day priced half hour by half hour, at the price in force when the house used the energy. Until now it was priced at the average rate of what was bought, and on Flux nearly all of that is bought in the cheap three hours for the battery, so "Grid-only would have cost" came out at about the cheap rate and "Saved today" at roughly half what the Dashboards Savings page showed for the same day. Past days are re-priced the same way where the half-hour record and Octopus's published prices still cover them; a day that cannot be re-priced keeps its old figure. On a tariff with one price all day nothing changes. The status the dashboards read also says what the Flux controller is doing while it holds the inverter, so a page no longer has to quote the manager's own decision, which reads "self consumption" through a 2am grid charge.

Every version is listed in the [version history](https://highsteads.github.io/SigenEnergyManager/changelog.html).

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
