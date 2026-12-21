---
title: Technical notes
nav_order: 10
has_children: true
---

# Technical notes

These are the working notes kept while the plugin was built. They are written for someone working on the plugin, not for everyday use, and they use the inverter's own terms. Everything a user needs from them is in the plain-English pages of this guide.

| Note | What it covers |
|---|---|
| [Flux controller](flux-controller.md) | How the Flux strategy was designed, tested and switched on at my house, including the checks made on the inverter before it was trusted. |
| [Weekend Happy Hour booking](happy-hour-booking.md) | How the plugin decides which Happy Hours to book, and what Octopus offer. |
| [Solar forecast, time of day](solar-time-of-day.md) | Which clock hour an Open-Meteo figure belongs to, the tests that showed the plugin had it an hour late, and why the learnt hourly factors are shown but not used. |
| [Solar forecast, shade](solar-shade.md) | The grid that says how much direct sun reaches each array from each patch of sky, how it was measured from the inverter's own strings, and the tests it had to pass. |
| [Developer changelog](plugin-changelog.md) | The technical record of each version — what changed inside, and why. |
