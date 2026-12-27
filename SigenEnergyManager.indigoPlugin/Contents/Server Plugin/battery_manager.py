#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    battery_manager.py
# Description: 24-hour sufficiency model — export surplus today, import only
#              when tomorrow's battery+solar falls short of tomorrow's daily load.
#              No overnight forced discharge.
# Author:      CliveS & Claude Opus 5; 3.12-3.16 Claude Opus 5.5
# Date:        05-08-2026; 3.12-3.13 26-09-2026; 3.14 27-09-2026; 3.15 01-10-2026;
#              3.16 02-10-2026
#              3.17: Codex GPT-6, 26-10-2026 (4:58am charging deadline)
#              3.18: Claude Fable 5.2, 10-11-2026
#              3.19: Claude Fable 5.2, 10-12-2026 (clip check: the tracking
#              factor may raise the forecast, never lower it)
#              3.20-3.22: Claude Opus 5.6, 24-12-2026
#              3.23: Claude Opus 5.6, 27-12-2026
# Version:     3.23
# 3.23 - A FULL BATTERY ON GO, INTELLIGENT GO AND INTELLIGENT FLUX is topped up only when it has
#       room, as on Agile, and in the last half hour of the window for LAST_TOP_UP_KWH. On Agile
#       a top-up that could not finish before the price goes up waits. charge_stalled_pct: where
#       the battery stopped taking a charge counts as full. No sum on Flux changes.
# 3.22 - ON AGILE A FULL BATTERY IS TOPPED UP ONLY WHEN IT HAS ROOM for AGILE_TOP_UP_KWH. A dull
#       day is short by more than the battery holds, so a one-minute charge began every ten.
# 3.21 - ON AGILE, 6AM TO 4PM, THE REST OF TODAY COMES FIRST (rest_of_today) and tomorrow waits
#       for its prices (import_waits). Until dawn it counted the whole day's need, what had been
#       used already included, and could buy only before dawn: noon, on a dull day. Then it
#       bought tomorrow at the afternoon's price. Agile alone; no other tariff's sum changed.
# 3.20 - A DAY TOO DULL TO HAVE AN HOUR OF USEFUL SUN STILL HAS A MORNING (next_dawn). It had
#       no entry in dawn_times and was skipped, so the night ran on to the day after. On
#       24-12-2026 the forecast sat about the 500 Wh line and the battery at dawn went from
#       28 to 7 kWh and back five times. Now no morning runs past noon.
# 3.18 - Decision.soc_at_dawn_kwh defaults to None, not 0.0. Fifteen decisions (VPP and
#       Saving Session exports, free hours, stand-downs) are made without a dawn forecast,
#       and the plugin published their 0.0 as a forecast of an empty battery.
# 3.16 — (review 02-10-2026) THE FLOOD DRAIN STOPS AT THE FLUX MINIMUM. On Flux the
#       overnight pre-drain went to 40% at the 9.7p export rate and the 02:00 charge
#       (flux_strategy.CHARGE_MIN_PCT, 50%) bought it straight back at 14.6p. On Flux
#       the drain floor is now at least that minimum, for a new drain and one already
#       running; other tariffs are unchanged. The drain's reason also prints the
#       export rate it was priced at instead of a hard-coded "12p".
# 3.15 — THE CHEAP WINDOW HAS A FALLBACK THAT KEEPS THE 50% MINIMUM. 1-Oct-2026:
#       Octopus had published no October Flux export price, so the Flux controller
#       could not plan; the manager bought to its own household target (44%), went back
#       to self consumption at 03:48 and the house ran on the battery until 5am. On Flux,
#       inside 02:00-05:00, whenever Flux is not running the window, the manager now
#       does what Flux would: charges to the highest of the agreed minimum
#       (snapshot.cheap_window_min_pct, from flux_strategy.cheap_window_minimum_pct, so
#       one rule and one owner), tomorrow's household target and the power-cut floor,
#       and holds the battery there until 05:00 with the house on the cheap grid. The
#       import carries import_purpose CHEAP_WINDOW_PURPOSE so plugin.py runs it to the
#       end of the window instead of stopping at the target.
# 3.14 — THE DAY BUYS NOTHING BUT FREE HOURS AND AXLE COVER. CliveS, 27-Sep-2026:
#       "the only time during the day that we import is when we have free hours or
#       the battery gets near the lower battery limit", plus an Axle event the
#       battery cannot cover. (1) The day-rate peak top-up (3.12) is gone: it bought
#       at 24.4p to spare the house the 34.1p peak. (2) A TOU tariff whose cheap
#       window is not known, or opens after sunrise, now HOLDS (warning + one
#       Pushover a day) instead of buying at once at 10 kW, which a single failed
#       Octopus slot fetch could trigger at any hour. (3) New EVENT-COVER branch:
#       the plugin works out (flux_strategy.event_cover) whether the battery,
#       running the house, reaches an announced Axle event holding the event and
#       the house to 02:00; when it would not, and it is time, this buys the gap.
#       (4) The tariff defaults to UNKNOWN, never Tracker, until Octopus answers.
# 3.13 — (1) THE DAWN PROJECTION COUNTS A DULL AFTERNOON. battery_at_dusk used
#       max(0, solar - home), so a house that outran the panels before dusk drained
#       nothing and the projection kept energy already spent. Now signed, floored at
#       the health cutoff. (2) THE CHEAP WINDOW IS THE FLUX CONTROLLER'S. With
#       snapshot.flux_owns_cheap_window the TOU planner and the resilience top-up
#       leave tomorrow's charge to Flux instead of scheduling their own, which used
#       to pre-empt Flux at 02:00 and charge to the manager's smaller target (live
#       26-Sep-2026). The day-rate peak top-up stays with the manager.
# 3.12 — THE DAY RATE BUYS ONLY THE PEAK. On Go/Flux, a battery that could not last to
#       the cheap window bought tomorrow's whole shortfall at once at the day rate. But
#       running out first only puts the house on the grid at that same day rate, so the
#       early purchase added the round-trip loss and nothing else. Live 26-Sep-2026: four
#       starts before midday, target 34% -> 40% -> 37% -> 54% (it was current SOC plus
#       tomorrow's gap, so it rose with the battery), 2am 14.6p twelve hours away. Now
#       tomorrow always waits for the cheap window, and _plan_peak_topup buys at the day
#       rate only what the Flux peak would otherwise cost at the peak rate, when that beats
#       day_rate / efficiency + wear by PEAK_TOPUP_MIN_MARGIN_P. The target is an absolute
#       level (reserve + peak demand + the run-up) and the start needs a 1 kWh gap and buys
#       0.5 kWh over, so it cannot ratchet or stop-start. import_needed also holds on, once
#       a plan is running or queued, until the shortfall is genuinely gone.
# 3.11 — BANK-FIRST export hold. The daytime overflow gate decided to sell on a
#       FORECAST, and the forecast is not good enough to bear that weight: over the
#       plugin's own 132 accuracy records the mean absolute error is 7.54 kWh (median
#       6.65, worst 23.79) and it over-predicts on 82 of 132 days. The engage margin
#       it was judged against is 1.0 kWh — roughly a seventh of the noise, against a
#       signal biased the wrong way. So the gate was not measuring a surplus, it was
#       sampling forecast error and calling the positive half a surplus.
#       Live on 31-Aug-2026: engaged 08:01 at SOC 56.9% on a claimed 10.4 kWh surplus,
#       capped the battery to 967W for 5h28m, released at 13:29 with the claim down to
#       0.0 kWh and SOC only 69.5%. 10.6 kWh sold at 12p that the house then had to buy
#       back at 25-30p. Four of the five days to 30-Aug exported without ever reaching
#       90%.
#       The fix delays the START of export until measured SOC reaches the gate, on days
#       whose forecast is too small to saturate the DNO export cable. Clipping is the
#       only thing early export buys, and clipping is a RATE problem: of 11 measured
#       days whose peak half-hourly surplus stayed at or below the 4 kW cap, ZERO
#       clipped anything, and the smallest day that clipped anything made 41.22 kWh.
#       Below the threshold there is therefore nothing to gain by selling early — the
#       surplus is still there in the afternoon — while the asymmetry is stark: selling
#       and then missing the SOC target costs 13-18p/kWh, holding back costs nothing.
#       Deliberately consulted ONLY on the ENGAGE path, so it can delay a start and can
#       never stand a running export down. That one-sidedness is what keeps the v3.10
#       stability argument intact: the set of ticks that engage is a strict subset of
#       today's, so the transition count is bounded above by today's.
#       Owner's requirement, verbatim (CliveS, 31-Aug-2026): "The most important
#       requirement is to get the battery to 95% each day and if that means no export
#       then that is fine."
# 3.10 — Solar overflow gets HYSTERESIS + a re-engage dwell. The physics gate was a
#       hard cut at exactly zero, so whenever the day's physics surplus sat on the
#       boundary the decision flapped: measured 05-Aug-2026, nine transitions in one
#       day and four in twenty minutes, at physics surplus 0.0 / 0.4 / 0.2 kWh. Each
#       flip costs a full decision audit plus five Modbus writes, and — worse — export
#       stops during every gap, so PV surplus banks into an already-high battery with
#       the DNO cap unused. Exactly the clipping the feature exists to prevent.
#       It self-destabilises rather than merely being noisy: engaging caps the charge,
#       so SOC climbs slower, so headroom to 100% stays large, so the surplus falls
#       back under zero — releasing then fills the battery fast and pushes it back over.
#       Cloud (PV 8146W -> 2152W in 12 min here) just adds noise on top of that loop.
#       Fix is asymmetric, in the safe direction: ENGAGE needs surplus >= 1.0 kWh and
#       at least 10 min since the last release; RELEASE is unchanged at < 0 and stays
#       immediate, so dusk, a storm or a collapsing forecast still stands it down on
#       the very next tick. Nothing can hold a stale cap. All four of the afternoon's
#       re-engages would have been refused by the threshold alone; the dwell is
#       belt-and-braces for a surplus that genuinely crosses 1.0 briefly.
#       Same idea as SOLAR_OVERFLOW_CAP_DEADBAND_W, which has always damped cap
#       REWRITES — it was simply never applied to the engage/release boundary itself.
#       New snapshot field solar_overflow_released_at (None = no release this run).
# 3.9 — Europe/London conversion consolidated into ONE implementation
#       (_london_tz / _london_localise / _to_london) used by all five sites that
#       needed it, and stdlib zoneinfo is now PREFERRED over pytz.
#       WHY: the conversion was five hand-rolled copies. Three had a zoneinfo
#       fallback and two did not, so without pytz those two silently returned
#       UTC — the day-of-week profile lookup read the wrong half-hour slot and
#       the cheap-window scheduler was an hour out, for the whole of BST, with
#       nothing logged. Not a crash; a quietly wrong answer.
#       Live installs were never affected (pytz>=2024.1 is pinned and bundled),
#       but Packages has been wiped and rebuilt more than once on this system,
#       and zoneinfo is stdlib from 3.9 so it cannot go missing the same way.
#       _london_localise exists because pytz and zoneinfo need DIFFERENT calls
#       to attach a zone to a naive local time — tz.localize(naive) vs
#       naive.replace(tzinfo=tz). Using zoneinfo's form on a pytz zone yields
#       LMT (-00:01 for London), which is precisely the detail a copied block
#       gets wrong. One function, so it can only be got wrong once.
#       Behaviour is unchanged wherever pytz is present. Tests now pass with AND
#       without pytz (434, 0 skipped, both ways) — previously 4 failed and 2
#       silently skipped on any runner lacking it.
# 3.8 — Solar overflow charge is paced to a TARGET SOC (default 90%), not to 100%.
#       required_charge_kw is subtracted from export BEFORE the DNO cap is applied, so
#       a 100% target spends the low-surplus morning buying SOC out of exportable kWh
#       and still meets the afternoon peak with less headroom than it started with —
#       clipping anyway. Owner's actual requirement (CliveS, 20-Jul-2026): "I do not
#       need to get to 100%, it means the chance of clipping is greater. Anything above
#       90% is great, above 85% is still OK", 80%+ ample for a power cut. The target is
#       a GOAL not a ceiling — above-cap excess still charges past it, so bright days
#       finish high anyway out of surplus that would otherwise have been clipped.
#       Modelled on 20-Jul's measured curve: 100% -> 45.0 kWh export / 1.53 kWh clipped
#       / ends 91.1%; 90% -> 46.6 kWh / NOTHING clipped / ends 90.8%. New snapshot
#       fields solar_overflow_target_pct / solar_overflow_min_end_pct / storm_active.
#       A storm restores the 100% target (the one time a full battery is worth clipping
#       for) while keeping the pacing lazy, so it is never force-charged out of export
#       when the day's own solar would have got there. NO dull-day guard in the pacing:
#       the physics gate already refuses to export unless remaining solar exceeds the
#       room to 100%, and it re-evaluates every tick — a lower target keeps SOC lower,
#       so the gate bites EARLIER and the end-of-day level protects itself. The floor
#       pref is therefore just a clamp against a mis-set target. +11 contract tests,
#       including a pin that target=100 reduces to the exact pre-3.8 formula.
# 3.7 — _compute_flood_preview: the flood-export gate math extracted into one pure,
#       side-effect-free method (no daytime guard) — the single source of truth.
#       _check_flood_prevention now consumes it (control behaviour unchanged) and the
#       plugin publishes it (sigen_flood_preview.json) so the openmeteo advisory reports
#       the SAME gate instead of re-deriving it and drifting (the 23/24-Jun-2026 case).
#       compute_flood_preview() is the public entry (recomputes the pure 24h balance so
#       evaluate()'s control path is untouched). would_fire = the gate minus the daytime
#       guard, so a daytime advisory run gets a forward 'would it fire tonight' signal.
# 3.6 — VPP override now self-drives the export window (ACTION_VPP_EXPORT) instead
#       of standing down for Axle. Axle settle on the meter reading so exporting it
#       ourselves counts identically, and their cloud dispatch is unreliable (no-show
#       10-Jun-2026, Axle acknowledged a SigEnergy-API fault). Plugin.py drives
#       night_export for the window and ignores Axle's start/stop.
# 3.5 — Decision dataclass gains an `audit_trail: List[Tuple[str, str]]` field;
#       evaluate() populates it at every branch (CONTEXT, BALANCE, OVERRIDE,
#       RESILIENCE, FLOOD-PREP, IMPORT, OVERFLOW, RELEASE-OVERFLOW, DEFAULT)
#       so the whole decision tree — both matched and considered-but-skipped
#       branches — is visible in a single audit block.  Plan-object pattern
#       lifted from mlamoure/indigo-auto-lights; same shape already applied to
#       openmeteo_battery_optimiser v3.6 and octopus_tracker_rate v1.2 (the
#       three together = "every Sigenergy-touching decision script audits its
#       reasoning the same way").  Logged by plugin.py _log_manager_decision on
#       action change (no per-poll spam).  Pure additive — audit_trail defaults
#       to [] so existing tests in test_battery_manager.py are unaffected.
# 3.4 — flood prevention also subtracts Axle VPP export scheduled on the refill
#       day (treated as extra demand). Pro-rated for events that span midnight.
# 3.3 — flood prevention now gates on the *refill-day* solar forecast
#       (today's when dawn is later today; tomorrow's otherwise). Fixes the
#       21-May-2026 incident where a post-midnight check used the day-after's
#       forecast and dumped the battery into a poor-today/sunny-day-after pair.

import math
from dataclasses import dataclass, field, replace
from flux_strategy import FLUX_CHARGE_END
import economics
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Tuple


# ══════════════════════════════════════════════════════════════════════════════
# Europe/London time — ONE implementation, used by every site in this module
# ══════════════════════════════════════════════════════════════════════════════
# This module makes several decisions against LOCAL wall-clock time: the day-of-
# week profile lookup, dusk, the tariff cheap-window boundaries and the local
# midnight the overnight drain is measured to. Getting the zone wrong is not a
# crash — it is an answer that is quietly one hour out for eight months a year.
#
# It used to be five hand-rolled copies of the conversion. Three had a
# stdlib-zoneinfo fallback and two did not, so those two silently returned UTC
# whenever pytz was missing and the affected tests failed with 16.0 != 18.0 and
# '22:45' != '23:45' — both exactly the BST offset. Duplication is why the two
# were missed when octopus_api was given the same fix in v5.22.1 (27-May-2026).
#
# v5.56.0: the implementation moved OUT of this module into `london_time.py`,
# which sits below every module that needs it. v5.55.3 unified the five copies
# HERE and stopped, and plugin.py then turned out to have fifteen more and
# openmeteo_forecast four — including one whose zoneinfo branch omitted the fold
# mapping, so the ambiguous October hour resolved differently depending on which
# library was installed. The names below are kept as aliases so this module's
# own call sites and tests read the same as before.

from london_time import (            # noqa: E402  (see header — placed with its own comment block)
    london_tz       as _london_tz,   # noqa: F401  (re-export: this module's historical surface)
    london_localise as _london_localise,
    to_london       as _to_london,
)


# Import tariff key constants
try:
    from octopus_api import (
        TARIFF_TRACKER, TARIFF_GO, TARIFF_FLUX,
        TARIFF_IGO, TARIFF_IFLUX, TARIFF_AGILE,
        TARIFF_FLEXIBLE, TARIFF_UNKNOWN,
        TARIFF_WINDOWS,
        OCTOPOINTS_PER_PENNY,
    )
except ImportError:
    # Allow standalone testing without Indigo environment
    TARIFF_TRACKER  = "tracker"
    TARIFF_GO       = "go"
    TARIFF_FLUX     = "flux"
    TARIFF_IGO      = "igo"
    TARIFF_IFLUX    = "iflux"
    TARIFF_AGILE    = "agile"
    TARIFF_FLEXIBLE = "flexible"
    TARIFF_UNKNOWN  = "unknown"
    # Imported, not re-derived, for the same reason london_time is: a second copy
    # of a conversion rate is how two places end up disagreeing about money. The
    # fallback exists only so this module still imports without Indigo present.
    OCTOPOINTS_PER_PENNY = 8.0
    TARIFF_WINDOWS  = {
        "go":    {"cheap_start": "23:30", "cheap_end": "04:30"},   # 23:30-04:30 (5h) — live GO-FIX product (region F, verified 05-Jul-2026)
        "flux":  {"cheap_start": "02:00", "cheap_end": "05:00"},
        "igo":   {"cheap_start": "23:30", "cheap_end": "05:30"},   # 23:30-05:30 (6h)
        "iflux": {"cheap_start": "19:00", "cheap_end": "16:00"},   # 21h non-peak window
    }


# ============================================================
# Decision action constants
# ============================================================

def profile_for_weekday(snapshot, weekday_index):
    """The 48-slot profile for a Python weekday index (Mon=0 .. Sun=6).

    The single owner of "which curve belongs to which day" (5.118.0), beside
    need_for_weekday() which owns "which total". A day with a measured curve of
    its own gets it; every other day gets the blended curve.
    """
    day = _day_curve(getattr(snapshot, "day_profiles", None), weekday_index)
    return day if day is not None else snapshot.consumption_profile


def _day_curve(day_profiles, weekday_index):
    """A usable 48-slot curve for this weekday from `day_profiles`, or None."""
    try:
        day = (day_profiles or {}).get(weekday_index)
    except AttributeError:
        return None
    if day is not None and len(day) == 48:
        return day
    return None


def need_for_weekday(snapshot, weekday_index):
    """The expected daily house load for a Python weekday index (Mon=0 .. Sun=6).

    The single owner of "which figure belongs to which day". v5.104.0 split the
    old two-bucket weekday/weekend model into three and v5.105.0 pulled Monday
    out as the fourth, and this exists so that mapping lives in exactly one
    place — it used to be written out inline at three separate call sites, and
    it has now changed twice without either of them needing to be found again.
    """
    if weekday_index == 0:
        return snapshot.monday_kwh
    if weekday_index == 5:
        return snapshot.saturday_kwh
    if weekday_index == 6:
        return snapshot.sunday_kwh
    return snapshot.weekday_kwh


ACTION_SELF_CONSUMPTION = "self_consumption"   # default: battery covers home load
ACTION_START_IMPORT     = "start_import"        # begin charging from grid now
ACTION_STOP_IMPORT      = "stop_import"         # charging complete - return to self_consumption
ACTION_SCHEDULE_IMPORT  = "schedule_import"     # defer import to a cheaper/later window
ACTION_START_EXPORT     = "start_export"        # used by flood prevention pre-drain (v4.4+)
ACTION_STOP_EXPORT      = "stop_export"         # stop active legacy export (v3.x migration)
ACTION_SOLAR_OVERFLOW   = "solar_overflow"      # daytime: cap charge so PV surplus exports
ACTION_VPP_EXPORT       = "vpp_export"          # VPP event window: self-drive export (ignore Axle dispatch)
ACTION_SAVING_SESSION   = "saving_session"      # Octopus Saving Session: export above baseline for Octopoints
ACTION_HAPPY_HOUR_IMPORT = "happy_hour_import"  # Octopus Weekend Happy Hour: bank FREE grid electricity

# 3.15: Decision.import_purpose of the Flux cheap-window fallback. plugin.py runs an
# import with this purpose to the END of the window (the hardware cutoff stops the
# charging, the house stays on the cheap grid) rather than stopping at the target.
CHEAP_WINDOW_PURPOSE = "cheap_window"

# ── Octopus Saving Session export ───────────────────────────────────────────
# Below the Axle VPP override on purpose, and it is not close: Axle pays about
# £1/kWh, a Saving Session about 61 Octopoints/kWh = 7.6p/kWh (800 points = £1).
# Axle is worth ~13x per kWh, so it wins every conflict and it wins the stored
# energy too — this branch may only spend what Axle has no plan for.
SAVING_SESSION_MIN_KWH = 1.0     # below this the burst is not worth a mode switch


# ── Octopus Weekend Happy Hour import ───────────────────────────────────────
# The mirror image of the turn-down branch: an hour of FREE electricity, so the
# right move is to IMPORT as hard as the inverter allows and bank it.
#
# Octopus offers four 1-hour slots each Sunday (11:00-14:00 BST, measured
# 03-Sep-2026) and only the one the owner BOOKED carries joined=True. That is
# peak solar, so headroom — not the charge rate and not the fair-use cap — is
# almost always the binding constraint.
HAPPY_HOUR_FAIR_USE_KWH = 16.0    # Octopus's stated fair-usage limit per free hour
HAPPY_HOUR_MIN_KWH      = 0.5     # below this the mode switch is not worth making


def happy_hour_import_kwh(soc_pct: float,
                          capacity_kwh: float,
                          target_soc_pct: float,
                          charge_kw: float,
                          window_hours: float,
                          fair_use_cap_kwh: float = HAPPY_HOUR_FAIR_USE_KWH,
                          min_worthwhile_kwh: float = HAPPY_HOUR_MIN_KWH) -> float:
    """kWh worth importing during a booked Happy Hour. 0.0 = do not run.

    Three ceilings, whichever bites first:
      * HEADROOM to the configured target SOC — deliberately the target, NOT 100%.
        CliveS's standing rule is to stop short of full to protect the pack, and
        free electricity is not a reason to override a rule that exists for the
        battery's sake. It follows whatever `solarOverflowTargetSoc` is set to
        (93 live at the time of writing), so changing that moves this too.
      * The WINDOW — charge_kw x window_hours. At ~10 kW over one hour this is
        ~10 kWh.
      * Octopus's FAIR-USE cap. At one hour and 10 kW it cannot bind; honoured
        anyway so a future 2-hour slot or a bigger inverter cannot walk past it.

    Returns 0.0 rather than a token amount when there is nothing worth having —
    on a sunny Sunday the battery is usually already at target, and that is a
    legitimate "nothing to do", not a fault.
    """
    try:
        soc      = float(soc_pct)
        cap_kwh  = float(capacity_kwh)
        target   = float(target_soc_pct)
        rate_kw  = max(0.0, float(charge_kw))
        hours    = max(0.0, float(window_hours))
        fair_cap = max(0.0, float(fair_use_cap_kwh))
    except (TypeError, ValueError):
        return 0.0          # an unknown input is not a licence to guess
    if cap_kwh <= 0:
        return 0.0

    headroom = (target - soc) / 100.0 * cap_kwh
    kwh = min(headroom, rate_kw * hours, fair_cap)
    if kwh < max(0.0, float(min_worthwhile_kwh)):
        return 0.0
    return round(kwh, 2)


def saving_session_exportable_kwh(battery_at_dawn_kwh: float,
                                  reserve_pct: float,
                                  capacity_kwh: float,
                                  planned_vpp_kwh: float,
                                  export_cap_kw: float,
                                  window_hours: float,
                                  import_needed: bool,
                                  min_worthwhile_kwh: float = SAVING_SESSION_MIN_KWH) -> float:
    """kWh that may be exported during a Saving Session window. 0.0 = do not run.

    CliveS's rule, 03-Sep-2026: run the session burst as long as it does not take
    energy an Axle event needs, and as long as the house still reaches next
    morning WITHOUT importing.

    Both halves are expressed against the engine's own projection rather than a
    fresh model:

      * `battery_at_dawn_kwh` is what `_calculate_24h_balance` says the battery
        holds at next dawn if nothing changes — it already carries the solar
        still to come and the overnight drain.
      * `planned_vpp_kwh` is Axle export still scheduled TODAY (snapshot
        .vpp_today_kwh, future-only and pro-rated since v5.19.4). Subtracting it
        is what stops this branch spending Axle's energy — the "unless we can do
        both" half of the rule, priced rather than assumed.
      * `import_needed` is the engine's OWN verdict that tomorrow cannot be
        covered without buying. If it is already True, exporting more is exactly
        the wrong move and the answer is 0.0 whatever the arithmetic says.

    The reserve is a floor we must still be above at dawn, so it is subtracted
    from the dawn projection, not from the battery now.

    NB `battery_at_dawn_kwh` is CLAMPED at the health floor by its producer, so
    it cannot go negative to signal a deep shortfall — that is precisely what
    `import_needed` is for, and why this refuses on the flag rather than trying
    to read a shortfall out of a clamped number.
    """
    if import_needed:
        return 0.0
    try:
        dawn_kwh = float(battery_at_dawn_kwh)
        cap_kwh  = float(capacity_kwh)
        reserve  = float(reserve_pct) / 100.0 * cap_kwh
        vpp      = max(0.0, float(planned_vpp_kwh))
        window   = max(0.0, float(export_cap_kw)) * max(0.0, float(window_hours))
    except (TypeError, ValueError):
        return 0.0          # an unknown input is not a licence to guess
    if cap_kwh <= 0:
        return 0.0

    spare = dawn_kwh - reserve - vpp
    kwh   = min(spare, window)
    if kwh < max(0.0, float(min_worthwhile_kwh)):
        return 0.0
    return round(kwh, 2)

# Minimum percentage cheaper to justify waiting for tomorrow's Tracker rate
TRACKER_DEFER_THRESHOLD = 0.90   # tomorrow must be < 90% of today (10%+ cheaper)

# Minimum import quantity — below this don't bother charging
MIN_IMPORT_KWH = 0.5


# Minimum 24h surplus before daytime export is allowed.
# Below this the battery has barely enough for 24h — every kWh is worth more
# overnight (20p+) than as daytime export (12p flat).
MIN_EXPORT_KWH = 0.3

# Flood prevention — overnight pre-drain to create headroom for peak solar absorption.
# On high-SOC nights before very sunny days, a full battery at ~09:00 chokes off
# daytime export when the 4 kW DNO cap cannot route peak PV (7+ kW) fast enough.
# Pre-draining to TARGET% earns export revenue AND enables uninterrupted 4 kW export
# through peak hours because the battery has room to absorb the temporal surplus.
# Only fires when tomorrow solar >= MULT × tomorrow need (safe to refill without reimport).
FLOOD_PREV_SOC_THRESHOLD_PCT = 55.0   # min SOC % to trigger overnight pre-drain
FLOOD_PREV_TARGET_PCT        = 40.0   # drain to this SOC % before sunrise
FLOOD_PREV_FORECAST_MULT     = 3.0    # tomorrow solar must be >= this × tomorrow need

# 3.16 (review 02-10-2026): on Flux the drain stops at the cheap-window minimum. Below
# it, 02:00 buys straight back at 14.6p what the drain sold at the 9.7p night export
# rate. Imported from its one owner, flux_strategy.CHARGE_MIN_PCT (pure stdlib); the
# fallback mirrors it only so this module still imports on its own.
try:
    from flux_strategy import CHARGE_MIN_PCT as FLUX_CHARGE_MIN_PCT
except ImportError:
    FLUX_CHARGE_MIN_PCT = 50.0   # mirror of flux_strategy.CHARGE_MIN_PCT

# Solar overflow constants (daytime forecast-based export)
# Mode stays 0x02 (Max Self Consumption) throughout.
# Only HOLD_ESS_MAX_CHARGE register is reduced — PV is never suppressed.
SOLAR_OVERFLOW_MIN_CHARGE_W   = 200   # minimum charge cap floor (avoid writing 0W to register)
SOLAR_OVERFLOW_CAP_DEADBAND_W = 500   # only rewrite limit if cap changes by > this
SOLAR_DUSK_THRESHOLD_WH       = 500   # Wh/hr below which a slot is considered post-dusk

# v3.20 - by this hour (London) the night's part of a day is over, however little sun the
# forecast gives it. See BatteryManager.next_dawn.
LATEST_DAWN_HOUR = 12

# On Agile, between these hours, what the rest of today needs is planned first (3.21).
# The first is when the cheap night is over. The second is the start of the evening peak,
# when a half-hour costs half as much again: a charge for today has to begin before it,
# and tomorrow's prices are out by then.
AGILE_MORNING_HOUR = 6
AGILE_PEAK_HOUR = 16
# A charge stops at 98%, and a dull day is short by more than the battery holds. So on
# Agile, once full, it is topped up only when it has room for this much (kWh).
FULL_BATTERY_PCT = 98.0
AGILE_TOP_UP_KWH = 2.0
# 3.23: the same on Go, Intelligent Go and Intelligent Flux. In the last half hour
# of their cheap window this much is enough: what is not bought by then is bought dearer.
LAST_TOP_UP_KWH  = 0.5
LAST_TOP_UP_TIME = timedelta(minutes=30)

# v3.10 — hysteresis on the ENGAGE side of the physics gate. The gate asks whether
# today's remaining solar exceeds the room left in the battery; sitting on that
# boundary it used to flip every few minutes (see the header note). Requiring a
# margin to START, while leaving the STOP at zero, gives a dead band in the only
# direction that is safe: an export already running keeps running, and anything that
# genuinely ends the day's overflow — dusk, a storm, a collapsing forecast — still
# stands it down on the very next tick.
#
# 1.0 kWh is roughly ten minutes of clear-sky August surplus here, so a bright day
# still engages within a tick or two of genuinely qualifying, while the marginal
# afternoons that caused the flapping stay out. Erring late costs nothing against the
# self-sufficiency KPI: a kWh that stays in the battery beats one exported at 12p.
SOLAR_OVERFLOW_ENGAGE_KWH     = 1.0   # physics surplus needed to START capping charge
SOLAR_OVERFLOW_RELEASE_KWH    = 0.0   # fall below this to RELEASE (unchanged behaviour)

# Minimum quiet period after a release before overflow may re-engage. Belt-and-braces
# behind the threshold above: it bounds the transition rate no matter how the surplus
# moves. Deliberately one-sided — it can only DELAY an engage, never delay a release.
SOLAR_OVERFLOW_MIN_DWELL_MIN  = 10.0

# v3.8 — the charge PACING target. Until now the overflow charge was paced to reach
# 100% exactly at dusk, and because that pacing is subtracted from export BEFORE the
# DNO cap is applied, a high target spends the low-surplus morning buying SOC out of
# exportable kWh — then still meets the afternoon peak with less headroom than it
# started with, and clips anyway. Owner's actual requirement (CliveS, 20-Jul-2026):
# "I do not need to get to 100%, it means the chance of clipping is greater. Anything
# above 90% is great, above 85% is still OK", with 80%+ ample for power-cut cover.
#
# CRITICAL: this is a charging GOAL, not a ceiling. Once export is at the DNO cap the
# above-cap excess still has nowhere to go but the battery, so it charges straight past
# the target — you get the high finish for free, out of surplus that would otherwise
# have been clipped. Modelled on 20-Jul's measured curve: 100% target -> 45.0 kWh
# exported, 1.53 kWh clipped, ends 91.1%; 90% target -> 46.6 kWh exported, NOTHING
# clipped, ends 90.8%. Three-tenths of a point of finish for 1.6 kWh of export.
SOLAR_OVERFLOW_TARGET_SOC_PCT = 90.0
# The alternative target the log-only pacing shadow grades the live one against.
# Only meaningful while it DIFFERS from the live target: the shadow measures the
# export a stricter target forgoes, so comparing a target with itself measures
# nothing. 90.0 is the old live default, which makes the shadow answer "what is
# the 95% target costing in export?" for anyone who has moved to 95.
SOLAR_OVERFLOW_SHADOW_TARGET_SOC_PCT = 90.0
# Dull-day guard. If pacing to the target would leave the battery below this at dusk,
# the day is too weak to give kWh away — revert to the old 100% pacing and keep them.
SOLAR_OVERFLOW_MIN_END_SOC_PCT = 80.0

# v5.90.0 — intraday PV tracking and the measured-need model (Stage 3 of
# docs/daily-energy-revamp.md). The manager already evaluated every 60 s; the
# problem was that nothing MEASURED about today entered the decision.
PV_TRACKING_MIN_FORECAST_KWH = 2.0    # below this much elapsed forecast the ratio is noise
PV_TRACKING_FULL_WEIGHT_KWH  = 8.0    # elapsed forecast at which the ratio carries full weight
PV_TRACKING_MIN_FACTOR       = 0.6    # a dark morning cannot write off the afternoon
PV_TRACKING_MAX_FACTOR       = 1.3    # nor can a bright one promise more than the model + 30%


def pv_tracking_factor(actual_kwh, forecast_kwh, min_factor=None):
    """(factor, ratio) from today's measured PV against the forecast for the SAME
    elapsed hours, counted only while the inverter could take all the PV.

    ratio  = actual / forecast
    factor = 1 + w * (ratio - 1),  w = min(1, forecast / PV_TRACKING_FULL_WEIGHT_KWH)
    clamped to [PV_TRACKING_MIN_FACTOR, PV_TRACKING_MAX_FACTOR].

    The damping weight makes an early-morning reading count for little — one
    cloud over breakfast is not an afternoon — and the clamp bounds how far a
    single day may move the forecast. Returns (1.0, None) when the elapsed
    forecast is too small to judge or either input is unusable: no factor is
    a factor of exactly one, never a guess.

    `min_factor` replaces the lower clamp. The Axle cover passes 0.0 (5.125.4):
    a dark day must not be read as 60% of a bright forecast when the question is
    whether a £1/kWh event and the house until 2am are covered, and erring
    towards buying costs at most the day rate.
    """
    floor = PV_TRACKING_MIN_FACTOR if min_factor is None else float(min_factor)
    try:
        actual   = float(actual_kwh)
        forecast = float(forecast_kwh)
    except (TypeError, ValueError):
        return 1.0, None
    if forecast < PV_TRACKING_MIN_FORECAST_KWH or actual < 0.0:
        return 1.0, None
    ratio  = actual / forecast
    weight = min(1.0, forecast / PV_TRACKING_FULL_WEIGHT_KWH)
    factor = 1.0 + weight * (ratio - 1.0)
    factor = max(floor, min(PV_TRACKING_MAX_FACTOR, factor))
    return round(factor, 3), round(ratio, 3)


# ── Bank-first export hold (v3.11) ──────────────────────────────────────────
# Export is a RATE problem, not an energy one: PV is only ever clipped in a half
# hour whose surplus exceeds the DNO cap. Measured over 96 days of half-hourly
# data (May-Aug 2026): of 11 days whose peak half-hourly surplus stayed at or
# below 4 kW, ZERO clipped anything — still zero with the start SOC forced to
# 90%. The smallest day that clipped anything made 41.22 kWh.
#
# So below this threshold there is nothing to gain by exporting early, and the
# asymmetry is stark: exporting and then missing the SOC target costs 13-18p/kWh,
# while holding export back on a day that cannot clip costs nothing at all — the
# surplus is still there in the afternoon and still exports.
#
# 40.0 kWh, four ways: (a) simulated over 96 measured days it left clipping
# unchanged while lifting the days reaching 95% from 29 to 55; (b) 41.22 kWh is
# the empirical clipping floor; (c) the threshold behaves the same under both
# forecast series on disk, which agree on only 73 of 131 days; (d) 31-Aug-2026,
# the failure this exists for, carried a morning forecast of 35.6 kWh — a
# threshold of 35 would not have caught it.
#
# THE UNITS ARE RAW MODEL kWh, not bias-corrected. correctedTodayKwh is
# raw x band_factor and that factor reaches 1.199 around 30 kWh, so feeding the
# corrected figure to a raw-calibrated threshold would shift the gate by a fifth.
SOLAR_OVERFLOW_BANK_FIRST_MAX_KWH = 40.0

# The owner's requirement (CliveS, 31-Aug-2026): 95% every day, and no export is
# an acceptable price. This decides WHEN export may start, never how much: above
# the gate the existing pacing already sells the full surplus, because
# headroom_to_target clamps to zero and cap_w floors at MIN_CHARGE_W.
SOLAR_OVERFLOW_BANK_FIRST_SOC_PCT = 95.0

# Hard clamps on the two prefs that feed the above. 97 rather than 100 because SOC
# reached exactly 100.0 on only 4 of 122 recorded days, so a gate of 100 would be a
# near-permanent export ban — a typo must not be able to do that. 80 kWh exceeds
# the largest day ever recorded here (70.77 kWh, 25-Jun-2026), so the kWh clamp
# never restricts a legitimate setting.
SOLAR_OVERFLOW_BANK_FIRST_SOC_MAX = 97.0
SOLAR_OVERFLOW_BANK_FIRST_KWH_MAX = 80.0

# Hysteresis on the small -> big promotion (v5.106.0). A day already classified
# small is only released once the raw forecast clears the threshold by this much.
# MEASURED from six days of plugin logs, 10-15 Sep 2026, 06:00-15:00: the raw
# forecast wanders a median 5.7 kWh across a morning (max 9.0) and its largest
# single upward step is a median 3.0 kWh (max 7.4). A bare threshold therefore
# cannot tell a revision from a wobble — on 14-Sep-2026 a 0.7 kWh overshoot
# released the hold at 08:52 on a day that finished 4.3 kWh BELOW its pre-jump
# forecast. Six days is a thin sample; revisit it against a fuller season.
# One-sided deliberately: demotion to small stays immediate, because holding
# export back is the cheap error and selling early is the expensive one.
BANK_FIRST_PROMOTE_MARGIN_KWH = 5.0

# v5.111.1: what the bank-first gate did on this tick, in THREE states rather than
# two. The old pair was `holding` and `not holding`, and "not holding" silently
# covered two different things: the gate was asked and let the day through, and the
# gate was never asked at all because an earlier gate had already refused. They are
# not the same fact and must not share a value.
#
# LIVE, 19-09-2026. At 08:30 the hold engaged at SOC 36.0% against a 95% gate. At
# 08:31 the PHYSICS gate refused — the sun was still too weak to fill the battery —
# so the bank-first gate was not consulted, `holding` went False, and the plugin
# logged "Bank-first satisfied at 08:31 — SOC 36.0%, export handed back to the
# overflow gate". Nothing was satisfied and nothing was handed back: the battery
# peaked at 79% that day and not one kWh was exported before 16:00. Worse, the line
# latches once a day, so the genuine release — had the battery reached 95% that
# afternoon — would have been silent. The daily record's `released_local` took the
# same wrong stamp, and that record is what the four-week review reads.
#
# Same family as feedback_absent_state_is_never_a_match: a question that was never
# put, counted as a question that was answered.
BANK_FIRST_HOLDING   = "holding"     # the gate was asked and refused the day
BANK_FIRST_RELEASED  = "released"    # the gate was asked and let the day through
BANK_FIRST_NOT_ASKED = "not_asked"   # an earlier gate refused; the gate never ran


# ============================================================
# Data classes
# ============================================================

# Standard Octopus Flux peak window start, UK local hour (overflow pacing, v5.109.3).
FLUX_PEAK_START_HOUR = 16

# v5.109.5: hourly-mean forecast PV is multiplied by this before asking whether the
# rest of today could still clip.
#
# IT IS NOT A MARGIN THAT COVERS BROKEN-CLOUD BURSTS, AND THE COMMENT HERE USED TO SAY
# IT WAS. MEASURED 19-09-2026 over ten June-to-August days between 8 and 32 kWh, from
# this inverter's own ten-second history: the ratio of the day's largest INSTANT PV to
# its largest HOURLY MEAN ran 1.69 to 3.24, and was never once as low as 1.25. A factor
# that would genuinely cover the bursts is somewhere past 3.
#
# IT STAYS AT 1.25 ANYWAY, because the bursts are not worth covering. On the five of
# those ten days this check would have CLEARED, the energy the array made above the
# house-plus-export-cap ceiling came to 0, 0.045, 0, 0.016 and 0.217 kWh for the whole
# day — and that is the theoretical maximum, assuming a full battery at the instant of
# every burst. In practice it was zero on all five, because the battery peaked at 84.5,
# 87.4, 80.6, 77.4 and 96.2%: a battery with room in it swallows a burst, and there is
# nothing to throw away. Set against that, clearing the check moves up to the whole
# room between the pref target and 100% — 1.75 kWh here — from the standard export rate
# to the peak one. Raising the factor to something "honest" would make the check refuse
# on most days and forfeit tens of pence to avoid two.
#
# SO WHAT IT ACTUALLY DOES is bias the check toward refusing as the day gets brighter,
# which is the decision that matters: a day big enough to clip has hourly means far
# above the ceiling and is refused with or without the factor, while a dull day is
# cleared with or without it. 1.25 only moves the handful of days in between, and moves
# them in the safe direction. Judge any replacement on THAT, not on whether it bounds
# the gust — and re-measure before changing it, because the array and the export cap
# are what set the ratio.
#
# Method, so the next reader can repeat it: group device_history_<inverter> by local
# day and hour, compare max(pvpowerwatts) against avg(pvpowerwatts), and sum
# (pv - home - cap) over the samples where it is positive. The 28-Sep bank-first review
# carries the rest of this question.
FLUX_CLIP_GUST_FACTOR = 1.25


@dataclass
class TariffData:
    """Tariff-related information passed to the decision engine."""
    # UNKNOWN, never Tracker (5.124.0): a guessed tariff plans for prices the
    # house is not paying. Unknown runs self consumption and buys nothing.
    tariff_key:       str   = TARIFF_UNKNOWN
    today_rate_p:     Optional[float] = None   # pence/kWh
    tomorrow_rate_p:  Optional[float] = None   # pence/kWh (may be None until ~16:00)
    cheap_start:      Optional[str]   = None   # "HH:MM" local time (Go/Flux cheap window)
    cheap_end:        Optional[str]   = None   # "HH:MM"
    cheap_rate_p:     Optional[float] = None   # cheap window rate (Go/Flux)
    agile_slots:      List[Tuple[datetime, float]] = field(default_factory=list)
    # v3.12 — the other two Flux bands. `today_rate_p` is the rate in force NOW, so
    # at 03:00 it is the cheap rate; a day-rate purchase has to be priced on the
    # day band itself. None on Go (no peak) and on every non-TOU tariff.
    day_rate_p:       Optional[float] = None   # standard band (Go/Flux)
    peak_start:       Optional[str]   = None   # "HH:MM" local (Flux 16:00)
    peak_end:         Optional[str]   = None   # "HH:MM" local (Flux 19:00)
    peak_rate_p:      Optional[float] = None   # peak band import rate (Flux)
    # 5.134.1: False when Octopus has not been read since the restart, so an UNKNOWN
    # key means "no tariff yet" rather than "a tariff we do not recognise".
    tariff_fetched:   bool            = True

    @property
    def charging_end(self):
        """Control deadline, separate from the published tariff's cheap end."""
        if (self.tariff_key == TARIFF_FLUX
                and self.cheap_start == "02:00" and self.cheap_end == "05:00"):
            return FLUX_CHARGE_END.strftime("%H:%M")
        return self.cheap_end


@dataclass
class ManagerSnapshot:
    """Complete system snapshot passed to BatteryManager.evaluate()."""
    # Battery state
    current_soc_pct:    float = 0.0
    capacity_kwh:       float = 35.04
    efficiency:         float = 0.94     # round-trip, for import quantity calc

    # Manager settings
    dawn_target_pct:    float = 10.0     # deprecated in v4.0 (kept for plugin.py compat)
    health_cutoff_pct:  float = 1.0      # hardware discharge floor
    export_enabled:     bool  = False    # export MPAN active
    max_export_kw:      float = 4.0      # DNO export cap (kW)
    inverter_max_kw:    float = 10.0     # inverter charge/discharge ceiling (kW).
                                         # Added v5.83.0: the Happy Hour import decision
                                         # needs the CHARGE rate, and max_export_kw is the
                                         # DNO EXPORT cap (4 kW here) — a different number.
    export_rate_p:      float = economics.DEFAULT_EXPORT_RATE_P   # live export unit rate (p/kWh), for advisory revenue

    # Daily consumption estimates (24h sufficiency model)
    # Four day types. There was one "weekday" and one "weekend" figure until
    # 13-Sep-2026, and each buried a real difference: Saturday and Sunday are
    # 2.6 kWh apart (24.72 against 22.05 over 90 days), and Monday runs 1.3 kWh
    # above the rest of the working week (22.09 against a Tue-Fri mean of
    # 20.76). Tue-Fri is the reference bucket the other three are measured
    # against — see _need_scales() in plugin.py.
    # Read these through need_for_weekday(), never by hand: the mapping from a
    # weekday index to a figure is the kind of thing that ends up written out
    # in four places and fixed in three.
    weekday_kwh:        float = 22.0     # Tue-Fri daily load — the reference bucket
    monday_kwh:         float = 23.0     # Monday — washing and the week restarting
    saturday_kwh:       float = 30.0     # Saturday (washing, cooking, oven)
    sunday_kwh:         float = 28.0     # Sunday — busier than a weekday, quieter than Saturday

    # Live inverter readings
    pv_watts:               int   = 0
    house_load_watts:       int   = 0
    export_active:          bool  = False   # export active (flood prevention v4.4, or legacy v3.x)
    corrected_today_kwh:    float = 0.0     # bias-corrected forecast for today (kWh)
    corrected_tomorrow_kwh: float = 0.0     # bias-corrected forecast for tomorrow (kWh)
    # v5.65.0: the CONTROL path takes the per-day BAND factor, same as the
    # corrected_*_kwh figures beside it. It used to take `biasFactor`, the overall
    # kWh-weighted scalar whose own source comment in openmeteo_forecast.py reads
    # "display only" — so one energy balance mixed two different correction
    # scales. The bands diverge most exactly where it matters: on a raw-30 kWh day
    # the band was 1.199 against a global 0.885, 35% apart, so the engine
    # understated remaining solar on the marginal days where the 1.0 kWh overflow
    # threshold sits on the boundary. On a bright day the two agree within 3%,
    # which is why a sunny-afternoon spot check showed nothing wrong.
    # `bias_factor` is kept (still published, still display) — this is a second,
    # separately-sourced field, not a rename.
    bias_factor:            float = 1.0     # global kWh-weighted scalar — DISPLAY ONLY
    bias_factor_today:      float = 1.0     # per-day band factor — the control path uses THIS

    # Tariff data
    tariff: TariffData = field(default_factory=TariffData)

    # Forecast: hourly Wh dicts {"YYYY-MM-DD HH:00:00": wh_int}
    forecast_p50: Dict[str, int] = field(default_factory=dict)

    # Dawn times: {"YYYY-MM-DD": datetime} — first hour with meaningful PV
    dawn_times: Dict[str, datetime] = field(default_factory=dict)

    # Consumption profile: 48 half-hourly floats (kWh per slot)
    consumption_profile: List[float] = field(default_factory=list)
    # 5.118.0-5.121.0: a weekday's own 48, keyed by Python weekday (Mon=0 ..
    # Sun=6), for the days that have been measured — a Saturday's load falls in
    # the late morning, a Sunday's in the afternoon, a Monday's a little more in
    # the early evening; Tuesday to Friday share one curve. A day absent here uses
    # consumption_profile. Read through profile_for_weekday() / the day_profiles
    # argument, never by indexing it directly.
    day_profiles: Dict[int, List[float]] = field(default_factory=dict)

    # Current time
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    # VPP active — when True all battery commands are suppressed
    vpp_active: bool = False

    # VPP reserve: kWh to protect from export for an upcoming event
    vpp_reserved_kwh: float = 0.0

    # VPP export quantity expected on each local date (kWh). Pre-computed by
    # plugin.py and pro-rated for events that span midnight. "Future only" —
    # the portion of an ACTIVE event that has already happened is not counted.
    # Used by flood prevention to inflate refill-day demand.
    vpp_today_kwh:    float = 0.0
    vpp_tomorrow_kwh: float = 0.0

    # Octopus Saving Session: True only while a window the account has actually
    # JOINED is live and the feature is enabled. plugin.py owns that test — the
    # manager never talks to Octopus. Being joined is load-bearing: an un-joined
    # session pays nothing, so exporting into one would drain the battery for
    # the 12p export rate alone.
    saving_session_active:   bool  = False
    saving_session_hours:    float = 1.0
    # v5.106.0. OctoPoints per kWh for the live session, so the decision can PRICE
    # itself. One point is an eighth of a penny (octopus.energy/octoplus/), so the
    # 61-85 points/kWh seen on this account is 7.6-10.6p/kWh — worth taking when
    # tomorrow is already covered, and nowhere near an Axle dispatch. 0 = unknown,
    # which is reported as unknown and never as free.
    saving_session_points_kwh: float = 0.0

    # Octopus Weekend Happy Hour: True only while a BOOKED (joined) free-electricity
    # window is live and the feature is enabled. plugin.py owns that test.
    happy_hour_active:       bool  = False
    happy_hour_hours:        float = 1.0    # length of the live window (hours)
    # v5.135.0: the next booked free hour still to come TODAY (UTC start), and the
    # kWh it can put in the battery, so Solar Overflow leaves it room. None / 0.0
    # when there is none or the import is switched off. plugin.py owns that test.
    happy_hour_next_start:   Optional[datetime] = None
    happy_hour_next_kwh:     float = 0.0

    # Solar overflow state (from plugin.py store — passed in so manager is stateless)
    solar_overflow_active:     bool = False   # charge cap currently applied
    solar_overflow_charge_cap: int  = 0       # current cap in watts

    # When the overflow cap was last RELEASED (UTC), or None if it has not been
    # released this run. Feeds the v3.10 re-engage dwell. Passed in rather than kept
    # here so the manager stays stateless and the dwell is testable off snapshot.now
    # instead of a live clock.
    solar_overflow_released_at: Optional[datetime] = None

    # Solar overflow charge PACING target (v3.8). Charge is paced to reach this SOC at
    # dusk rather than 100% — see SOLAR_OVERFLOW_TARGET_SOC_PCT. A goal, not a ceiling:
    # above-cap excess still charges past it. Defaults keep pre-v3.8 behaviour reachable
    # by setting the target to 100.
    solar_overflow_target_pct:  float = SOLAR_OVERFLOW_TARGET_SOC_PCT
    solar_overflow_min_end_pct: float = SOLAR_OVERFLOW_MIN_END_SOC_PCT

    # ── Bank-first export hold (v3.11) ──────────────────────────────────────
    # RAW todayKwh, NOT correctedTodayKwh — see SOLAR_OVERFLOW_BANK_FIRST_MAX_KWH.
    # A whole-DAY total, not a remaining figure, so it does not drift down through
    # the day. That stability is what stops the classification wandering.
    raw_today_kwh: float = 0.0

    # True while the day is classified SMALL by the freshest COMPLETE forecast FOR
    # TODAY. Kept in step with that forecast in both directions (05-Sep-2026 fix —
    # it used to arm SMALL once and never clear, which held a genuinely big day for
    # its whole length and cost 101 minutes of clipped solar on 04-Sep-2026 — see
    # plugin.py's _record_bank_first_metrics for the full account). A degraded
    # fetch — partial, failed, or dated for the wrong day — changes nothing, which
    # is what stops one bad reading deciding the classification. Owned by
    # plugin.py's store so the manager stays stateless.
    bank_first_small_latched: bool = False

    # 0.0 = OFF, and that default is load-bearing: the existing overflow test
    # harnesses build a ManagerSnapshot without these fields, so a non-zero
    # default here would silently re-target 25 passing tests. plugin.py stays the
    # single owner of the live value, exactly as it is for the pacing target.
    solar_overflow_bank_first_max_kwh: float = 0.0
    solar_overflow_bank_first_soc:     float = SOLAR_OVERFLOW_BANK_FIRST_SOC_PCT

    # Storm warning active — raises the overflow target back to 100% (a storm is the one
    # time a genuinely full battery is worth clipping for). Set by plugin's
    # _apply_storm_override. Note the pacing stays LAZY even at 100%: if the day's own
    # solar will fill the battery anyway, nothing is force-charged out of export.
    storm_active: bool = False

    # Flood prevention state (from plugin.py store — so evaluate() can continue a running pre-drain)
    # 0.0 when inactive; set to the target SOC % when a flood-prevention export is running
    flood_prev_target_soc: float = 0.0

    # v5.90.0 — what has ACTUALLY happened today (from daily_energy via plugin.py).
    # Neutral defaults reproduce v5.89 behaviour exactly.
    pv_tracking_factor:  float = 1.0             # applied to remaining solar (damped, clamped)
    pv_tracking_ratio:   Optional[float] = None  # measured / forecast so far, for display
    home_today_kwh:      Optional[float] = None  # house use so far today (kWh); None = unknown
    home_today_partial:  bool = False            # True when the plugin missed part of today

    # v3.12 — added for the day-rate peak top-up (removed in 3.14).
    # reserve_floor_pct: the lowest SOC the house may draw the battery to while the
    # grid is up — plugin.py's _policy_discharge_floor_pct, i.e. the Flux backup
    # reserve when Flux is armed. 0.0 means "use health_cutoff_pct", which is what
    # every older harness gets.
    reserve_floor_pct:   float = 0.0
    # 3.14: an announced Axle event the battery cannot cover alone, worked out by
    # flux_strategy.event_cover. Active only once it is time to buy.
    event_cover_active:     bool  = False
    event_cover_target_pct: float = 0.0
    event_cover_reason:     str   = ""
    wear_p_per_kwh:      float = 2.0             # battery wear, pence per kWh cycled
    # True while an import is running or queued. Holds import_needed on until the
    # shortfall is genuinely gone, so a forecast wobble across MIN_IMPORT_KWH cannot
    # flip the plan off and on (26-Sep-2026: 11:24 on, 11:30 off, 11:36 on).
    import_pending:      bool = False
    # 3.23: the level (%) at which the battery last stopped taking a charge short of 98%,
    # or None. That is as full as it gets for now. Never set on Flux.
    charge_stalled_pct:  Optional[float] = None
    # v3.13 — the cheap window belongs to the Flux controller. plugin.py sets this
    # while Flux is armed on a Flux account and, inside the window, only while its
    # own plan is a charge or a hold with nothing outranking it. False on every
    # other tariff and whenever Flux cannot plan, so the manager's own cheap-window
    # import stays as the fallback (CliveS, 26-Sep-2026: "let Flux own 2am").
    flux_owns_cheap_window: bool = False
    # 3.15 — the agreed overnight minimum in force now (CHARGE_MIN_PCT on Flux inside
    # 02:00-05:00), 0.0 outside the window, on a booked free-hour day and off Flux.
    # Worked out by plugin.py with flux_strategy.cheap_window_minimum_pct.
    cheap_window_min_pct:   float = 0.0
    # review 06-12-2026 — is there a forecast at all, and which day is it for?
    # forecast_date is the local day corrected_today_kwh is FOR ("YYYY-MM-DD");
    # corrected_tomorrow_kwh is the day after it. Between local midnight and the
    # first fetch of the new day the forecast still describes yesterday, so its
    # "tomorrow" is today. "" is taken as today's local date, which is what every
    # older harness gets. Read the two totals through _forecast_day_kwh(), never
    # by hand.
    forecast_date:          str  = ""
    # False when there is no usable forecast: none fetched, a failed or partial
    # fetch, or no hourly figures for its days. plugin.py owns that test
    # (_forecast_validity). An unknown forecast is not a forecast of zero sun.
    forecast_valid:         bool = True
    # Mean measured PV per day over the last week (kWh): what the import check
    # uses in place of an unknown forecast. None = that is not known either, and
    # the manager then buys nothing for tomorrow beyond the reserve.
    recent_pv_mean_kwh:     Optional[float] = None
    # Set only when the forecast held is a PARTIAL fetch: how many arrays answered
    # and how many there are. The import check then uses the lower of the weekly
    # mean and the partial total scaled up to all the arrays. None = not partial.
    forecast_arrays_ok:     Optional[int] = None
    forecast_arrays_total:  Optional[int] = None


# What the import check's solar figure is (SufficiencyBalance.solar_basis).
SOLAR_BASIS_FORECAST = "forecast"   # the forecast for the refill day
SOLAR_BASIS_AVERAGE  = "average"    # no forecast: the last week's measured mean
SOLAR_BASIS_UNKNOWN  = "unknown"    # no forecast and no mean: nothing to plan on


@dataclass
class SufficiencyBalance:
    """Result of the 24-hour sufficiency check.

    Replaces DawnViability (v3.x). Models energy over a full 24-hour horizon:
      surplus_kwh  = battery + remaining_solar_today  - need_24h
      import check = battery_at_dawn + tomorrow_solar < tomorrow_need
    """
    # Current state
    battery_kwh:              float = 0.0    # current battery energy (kWh)
    remaining_solar_kwh:      float = 0.0    # bias-corrected solar remaining today (kWh)
    remaining_home_to_dusk_kwh: float = 0.0  # home consumption from now to dusk (kWh)
    is_daytime:               bool  = False  # True between dawn and dusk
    dusk_dt:                  Optional[datetime] = None
    dusk_slot:                int   = 48     # 48-slot profile index for end of daytime
    hours_to_dusk:            float = 0.0

    # 24-hour demand and surplus
    need_24h_kwh:             float = 22.0   # energy needed for next 24h (weekday/weekend)
    surplus_kwh:              float = 0.0    # battery + remaining_solar - need_24h
                                             # positive = export eligible

    # Tomorrow planning
    battery_at_dawn_kwh:      float = 0.0    # projected battery at next dawn (kWh)
    tomorrow_solar_kwh:       float = 0.0    # tomorrow's corrected forecast (kWh)
    available_tomorrow_kwh:   float = 0.0    # battery_at_dawn + tomorrow_solar
    tomorrow_need_kwh:        float = 22.0   # tomorrow's expected load (weekday/weekend)
    import_kwh:               float = 0.0    # net energy deficit at battery terminals
    import_kwh_grid:          float = 0.0    # energy from grid (= import_kwh / efficiency)
    import_needed:            bool  = False

    # Dawn planning
    dawn_dt:                  Optional[datetime] = None
    hours_to_dawn:            float = 8.0
    expected_overnight_kwh:   float = 0.0    # consumption from now to dawn
    # v5.90.0
    pv_tracking_factor:       float = 1.0    # factor applied to remaining_solar_kwh
    need_today_used_kwh:      Optional[float] = None   # measured house use so far, when measured
    need_today_measured:      bool  = False  # True when need_24h = used so far + profile remainder
    # review 06-12-2026. The tomorrow_* fields above describe the REFILL day, the
    # day the next dawn falls on: tomorrow before local midnight, today after it.
    # tomorrow_solar_kwh is always the forecast's own figure (0.0 when it has none
    # for that day), because the flood gate reads it and must never export on an
    # estimate. solar_used_kwh is what the import check counted, and solar_basis
    # says what that was.
    refill_is_today:          bool  = False
    solar_basis:              str   = SOLAR_BASIS_FORECAST
    solar_used_kwh:           float = 0.0
    # review 06-12-2026 (batch C audit). How far the dawn projection runs UNDER the
    # discharge reserve, 0.0 when it does not. The battery itself stops at the
    # reserve and the grid carries the house for this much; a charge bought now is
    # drawn on in the grid's place, so this much of it is gone again by dawn. It is
    # not part of the day's shortfall (import_kwh): it is added to the level a
    # household charge is taken to (_household_import_target).
    drawn_before_dawn_kwh:    float = 0.0
    # 3.21: Agile, 6am to 4pm. The import check is for the house from now to midnight and
    # no longer, and available_tomorrow_kwh, tomorrow_need_kwh and solar_used_kwh are for
    # those hours.
    rest_of_today:            bool  = False


@dataclass
class Decision:
    """Battery management decision returned by BatteryManager.evaluate()."""
    action:          str   = ACTION_SELF_CONSUMPTION
    reason:          str   = ""
    power_watts:     int   = 0
    target_soc_pct:  float = 0.0
    scheduled_time:  Optional[datetime] = None   # for deferred imports
    dawn_viable:     bool  = True
    # None = this decision made no dawn forecast (a VPP or Saving Session export,
    # a free hour, a stand-down). It defaulted to 0.0 until 5.145.1, and the plugin
    # published that as a forecast of an empty battery.
    soc_at_dawn_kwh: Optional[float] = None
    import_kwh:      float = 0.0
    export_kw:       float = 0.0    # kW being exported (solar overflow)
    # v5.100.0 — the import planner found a genuine tomorrow deficit and no price to
    # buy it at (no Agile rates, unpriced half-hours, an unrecognised tariff) and is
    # HOLDING on self-consumption rather than importing blind. plugin.py warns and
    # pages once a day on the flag; import_held_why is the plain phrase it quotes.
    import_held:     bool  = False
    import_held_why: str   = ""
    # 3.21: the charge that is held was for the rest of today, not for tomorrow.
    import_held_today: bool = False
    # 3.21: tomorrow is short, and on Agile it is left until its own prices are out.
    import_waits: bool = False
    # v5.101.0 — what an Agile import (or hold) is FOR: "tomorrow" buys the deficit
    # and is gated on the round-trip comparison; "reserve" buys the power-cut floor
    # and is not. plugin.py words the hold notice from it. v5.117.0: the flat/TOU
    # resilience buffer is tagged "reserve" too, and only a "reserve" import fires
    # the Emergency Import Triggered event. 3.15: CHEAP_WINDOW_PURPOSE also makes
    # plugin.py hold the import to the end of the window.
    import_purpose:  str   = "tomorrow"
    # v3.11 — set when the bank-first gate is what refused the overflow branch.
    # Carried as a FLAG, not as text: the overflow reason string is already close
    # to the 255-char device-state limit and two tests assert on its literal text.
    # plugin.py composes the log line and the device state from these.
    bank_first_holding:  bool  = False
    bank_first_gate_pct: float = 0.0
    # v5.111.1 — the three-state companion to bank_first_holding above. `holding` is
    # the same fact as that flag; the other two split what "False" used to conflate.
    # Anything that reports a RELEASE must read this, never the flag — see the
    # BANK_FIRST_* constants for the live failure that followed from not doing so.
    bank_first_state:    str   = BANK_FIRST_NOT_ASKED
    # v3.5 — Plan-object audit trail: (tag, message) tuples appended at every
    # branch evaluate() considers (matched OR skipped).  Plugin logs this on
    # action change to make the WHY visible without re-running with debug on.
    audit_trail:     List[Tuple[str, str]] = field(default_factory=list)


# ============================================================
# BatteryManager
# ============================================================

def _export_rate_p(snapshot):
    """The export rate, pence per kWh, a preview's revenue is worked out at.

    The snapshot's own rate when it holds a number, a real nought included
    (`rate or 12.0` read a nought as missing). When it holds none, the one
    fallback in economics.py, read at the time of asking.
    """
    rate = getattr(snapshot, "export_rate_p", None)
    try:
        rate = float(rate)
    except (TypeError, ValueError):
        return economics.DEFAULT_EXPORT_RATE_P
    return rate if math.isfinite(rate) else economics.DEFAULT_EXPORT_RATE_P


def _spoken_hm(hm):
    """ "16:00" -> "4pm", "02:30" -> "2:30am": a tariff boundary as a person says it."""
    try:
        h, m = (int(x) for x in str(hm).split(":"))
    except (TypeError, ValueError):
        return str(hm)
    if h == 12 and m == 0:
        return "midday"
    if h == 0 and m == 0:
        return "midnight"
    suffix = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12}{suffix}" if m == 0 else f"{h12}:{m:02d}{suffix}"


def _balance_extras(balance):
    """v5.90.0 suffix for reason/audit lines: the tracking factor when it is
    doing anything, and the measured need when it was measured. Empty otherwise,
    so every pre-5.90 line reads exactly as it did."""
    parts = []
    try:
        f = float(getattr(balance, "pv_tracking_factor", 1.0) or 1.0)
    except (TypeError, ValueError):
        f = 1.0
    if abs(f - 1.0) > 0.005:
        parts.append(f"solar tracking x{f:.2f}")
    if getattr(balance, "need_today_measured", False):
        parts.append(f"need today {balance.need_24h_kwh:.1f} kWh "
                     f"({balance.need_today_used_kwh:.1f} used)")
    return (" | " + " | ".join(parts)) if parts else ""


def _refill_word(balance, capital=False):
    """The day the battery must cover next, as a person says it.

    review 06-12-2026 (batch C). Before local midnight that day is tomorrow; after
    it the next dawn falls today. The reasons said "tomorrow" at every hour, so at
    3am a line about today's sun and today's need named the wrong day.
    """
    if getattr(balance, "rest_of_today", False):
        word = "the rest of today"
    else:
        word = "today" if getattr(balance, "refill_is_today", False) else "tomorrow"
    return word.capitalize() if capital else word


def _forecast_note(balance):
    """Reason suffix when the import check had no forecast to work from (review
    06-12-2026). Empty on a normal day, so every other reason reads as it did."""
    basis = getattr(balance, "solar_basis", SOLAR_BASIS_FORECAST)
    if basis == SOLAR_BASIS_AVERAGE:
        return (f". Solar forecast unavailable, using the last week's average sun "
                f"(about {balance.solar_used_kwh:.0f} kWh a day)")
    if basis == SOLAR_BASIS_UNKNOWN:
        return (". Solar forecast unavailable and no recent average to use in its "
                f"place, so nothing is bought for {_refill_word(balance)} beyond the "
                "reserve")
    return ""


class BatteryManager:
    """24-hour sufficiency battery decision engine (v4.0).

    Philosophy:
    1. Export surplus today: if battery + remaining solar exceeds today's 24h
       consumption, cap charge rate so excess PV flows to grid via the export
       connection. Export starts early on sunny days rather than waiting for 90%.
    2. Import only for tomorrow — and only when there is a rate benefit:
       - TOU tariffs (Go/Flux/Agile): import during cheap window. Rate saving
         (15-20p/kWh) far outweighs 6% round-trip conversion loss (~1.4p/kWh).
       - Flat-rate tariffs (Tracker/Flexible): do NOT pre-charge battery.
         When battery is low, the inverter imports direct from grid to house with
         ZERO conversion loss. Pre-charging wastes ~6% at no rate benefit.
         Exception: defer to 00:05 if tomorrow's Tracker rate is 10%+ cheaper.
    3. No overnight force-discharge: stays in Self Consumption mode (0x02) always.
    4. VPP events override all decisions — self-drive export for the window
       (meter-settled, so Axle's own dispatch is not relied upon).

    This class is stateless: it takes a ManagerSnapshot and returns a Decision.
    All state is managed by plugin.py.
    """

    def evaluate(self, snapshot: ManagerSnapshot) -> Decision:
        """Main entry point — evaluate system state and return a decision.

        Decision flow (first match wins):
          1. Overrides     — VPP / active flood-prevention export
          1b. Event cover  — an Axle event the battery cannot cover (3.14)
          2. Resilience    — flat-rate tariff overnight power-cut floor
          3. Flood prep    — overnight pre-drain before very sunny day
          4. Import        — tomorrow won't reach sufficiency without grid
          5. Overflow      — daytime export when surplus exceeds DNO cap
          6. Self-consume  — nothing else applies

        v3.5: every branch — matched OR considered-but-skipped — appends an
        entry to a local audit list which is attached to the returned Decision.
        Plugin.py logs the audit on action change.  Skip-reason text is short
        because each branch's full reasoning lives in the matched-case reason
        string; the audit captures the path through the tree, not the algebra.
        """
        audit: List[Tuple[str, str]] = []
        audit.append((
            "CONTEXT",
            f"SOC {snapshot.current_soc_pct:.1f}%, tariff={snapshot.tariff.tariff_key}, "
            f"export_enabled={snapshot.export_enabled}, vpp_active={snapshot.vpp_active}, "
            f"export_active={snapshot.export_active}"
        ))

        # 1. Overrides — VPP suspension or already-running flood prevention
        override = self._check_overrides(snapshot)
        if override is not None:
            audit.append(("OVERRIDE", f"matched -> {override.reason}"))
            override.audit_trail = audit
            return override
        audit.append(("OVERRIDE", (
            "skipped - vpp_active=False, no running flood export, "
            f"saving_session_active={snapshot.saving_session_active}, "
            f"happy_hour_active={snapshot.happy_hour_active}"
        )))

        # 24h sufficiency calc used by every later branch
        balance = self._calculate_24h_balance(snapshot)
        audit.append((
            "BALANCE",
            f"surplus {balance.surplus_kwh:.1f} kWh, import_needed={balance.import_needed}, "
            f"daytime={balance.is_daytime}, dawn SOC {balance.battery_at_dawn_kwh:.1f} kWh, "
            f"{_refill_word(balance)} need {balance.tomorrow_need_kwh:.1f} kWh"
            + _balance_extras(balance)
            + (" | refill day is today" if balance.refill_is_today else "")
            + (f" | solar from the {balance.solar_basis}"
               if balance.solar_basis != SOLAR_BASIS_FORECAST else "")
        ))

        # 1b. Event cover (3.14): the one daytime import that is not a free hour.
        cover = self._check_event_cover(snapshot, balance)
        if cover is not None:
            audit.append(("EVENT-COVER", f"matched -> {cover.reason}"))
            cover.audit_trail = audit
            return cover
        audit.append(("EVENT-COVER", (
            "skipped - no Axle event needs covering"
            if not snapshot.event_cover_reason else
            f"skipped - planned, not yet time: {snapshot.event_cover_reason}")))

        # 1c. The Flux cheap window when Flux is not running it (3.15).
        cheap = self._check_cheap_window_fallback(snapshot, balance)
        if cheap is not None:
            audit.append(("CHEAP-WINDOW", f"matched -> {cheap.reason}"))
            cheap.audit_trail = audit
            return cheap
        audit.append(("CHEAP-WINDOW", (
            "skipped - the Flux controller runs the cheap window"
            if snapshot.flux_owns_cheap_window else
            "skipped - not the Flux cheap window")))

        # 2. Resilience buffer (flat-rate any-time; TOU only in the cheap window
        #    when tomorrow is already covered; Agile in the cheapest block, v5.101.0
        #    — see _check_resilience_buffer)
        resilience = self._check_resilience_buffer(snapshot, balance)
        if resilience is not None:
            audit.append(("RESILIENCE", f"matched -> {resilience.reason}"))
            resilience.audit_trail = audit
            return resilience
        audit.append((
            "RESILIENCE",
            f"skipped - tariff={snapshot.tariff.tariff_key}, daytime={balance.is_daytime}, "
            f"SOC {snapshot.current_soc_pct:.1f}% vs dawn_target {snapshot.dawn_target_pct:.0f}%"
        ))

        # 3. Overnight flood prevention pre-drain (only if export enabled)
        if snapshot.export_enabled and not balance.is_daytime:
            flood = self._check_flood_prevention(snapshot, balance)
            if flood is not None:
                audit.append(("FLOOD-PREP", f"matched -> {flood.reason}"))
                flood.audit_trail = audit
                return flood
            audit.append(("FLOOD-PREP", "skipped - gate conditions not met (SOC or forecast)"))
        else:
            audit.append((
                "FLOOD-PREP",
                f"skipped - export_enabled={snapshot.export_enabled}, "
                f"daytime={balance.is_daytime}"
            ))

        # 4. Import takes priority: ensure tomorrow is covered before exporting today
        if balance.import_needed:
            decision = self._plan_import(snapshot, balance)
            # Only flag dawn as not viable when we're actually importing.
            # Flat-rate planners (Tracker/Flexible) may return self_consumption
            # intentionally — grid passthrough is more efficient than pre-charging.
            if decision.action in (ACTION_START_IMPORT, ACTION_SCHEDULE_IMPORT):
                decision.dawn_viable = False
            decision.soc_at_dawn_kwh = balance.battery_at_dawn_kwh
            if decision.import_purpose != "reserve":      # that one is its own size
                decision.import_kwh  = balance.import_kwh_grid
            decision.reason         += _forecast_note(balance)
            audit.append(("IMPORT", f"matched -> {decision.action}: {decision.reason}"))
            decision.audit_trail = audit
            return decision
        audit.append(("IMPORT", (
            "skipped - no forecast and no recent average, so nothing is planned for "
            f"{_refill_word(balance)}"
            if balance.solar_basis == SOLAR_BASIS_UNKNOWN else
            f"skipped - import_needed=False (battery+solar covers {_refill_word(balance)})")))

        # 5. Daytime solar overflow: export surplus PV that would otherwise be clipped
        # v3.11 — set when the bank-first gate is what refused, so plugin.py can log the
        # hold and publish it without re-deriving the decision. Note it stays False when
        # export is disabled entirely: a lockout or storm day must not be attributed to
        # banking, or the report would credit this feature with somebody else's refusal.
        _bank_first_holding = False
        _bank_first_state   = BANK_FIRST_NOT_ASKED
        if snapshot.export_enabled:
            overflow = self._check_solar_overflow(snapshot, balance)
            if overflow is not None:
                # Every ENGAGE gate passed, so bank-first was asked and let the day
                # through — unless a cap was already running, in which case
                # _check_solar_overflow took the release path and never walked the
                # engage gates at all. A running export is not evidence about a gate
                # that was not consulted.
                overflow.bank_first_state = (
                    BANK_FIRST_NOT_ASKED if snapshot.solar_overflow_active
                    else BANK_FIRST_RELEASED
                )
                audit.append(("OVERFLOW", f"matched -> {overflow.reason}"))
                overflow.audit_trail = audit
                return overflow
            # Name the gate that ACTUALLY refused, and quote the number it judged.
            # The old block quoted a physics surplus whatever had turned the day down,
            # so a 24h-surplus refusal read as a physics verdict — see
            # _overflow_skip_reason for why that matters most in the winter.
            _tag, _msg = self._overflow_skip_reason(snapshot, balance)
            audit.append(("OVERFLOW", _msg))
            # _overflow_skip_reason walks the SAME gate order, so its tag says how
            # far the walk got: "bank_first" means the gate refused, "unknown" means
            # every gate including it passed (a bug path, but an asked one), and any
            # earlier tag means it was never reached.
            if _tag == "bank_first":
                _bank_first_holding = True
                _bank_first_state   = BANK_FIRST_HOLDING
            elif _tag == "unknown":
                _bank_first_state   = BANK_FIRST_RELEASED
        else:
            audit.append(("OVERFLOW", "skipped - export not enabled"))

        # 5b. Release a previously-applied overflow cap if conditions no longer hold
        if snapshot.solar_overflow_active:
            release = Decision(
                action          = ACTION_SELF_CONSUMPTION,
                reason          = (
                    f"Solar overflow: conditions no longer met - releasing charge cap "
                    f"(24h surplus {balance.surplus_kwh:.1f} kWh, "
                    f"daytime={balance.is_daytime})"
                ),
                dawn_viable     = True,
                soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
            )
            audit.append((
                "RELEASE-OVERFLOW",
                "matched -> previously-applied overflow cap no longer applicable"
            ))
            release.bank_first_holding  = _bank_first_holding
            release.bank_first_state    = _bank_first_state
            release.bank_first_gate_pct = (
                float(snapshot.solar_overflow_bank_first_soc) if _bank_first_holding else 0.0
            )
            release.audit_trail = audit
            return release

        # 6. Default: nothing to do, sit on self-consumption
        default_decision = Decision(
            action          = ACTION_SELF_CONSUMPTION,
            reason          = (
                # A day that could not be judged must not read as "24h sufficient".
                (f"{_refill_word(balance, capital=True)} cannot be judged"
                 + _forecast_note(balance))
                if balance.solar_basis == SOLAR_BASIS_UNKNOWN else
                (f"24h sufficient - surplus {balance.surplus_kwh:.1f} kWh | "
                 f"{_refill_word(balance)}: {balance.available_tomorrow_kwh:.1f} kWh avail, "
                 f"need {balance.tomorrow_need_kwh:.1f} kWh"
                 + _balance_extras(balance)
                 + _forecast_note(balance))
            ),
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
        )
        audit.append(("DEFAULT", "matched -> self-consumption (no other branch applied)"))
        default_decision.bank_first_holding  = _bank_first_holding
        default_decision.bank_first_state    = _bank_first_state
        default_decision.bank_first_gate_pct = (
            float(snapshot.solar_overflow_bank_first_soc) if _bank_first_holding else 0.0
        )
        default_decision.audit_trail = audit
        return default_decision

    # ------------------------------------------------------------------
    # evaluate() decision branches — extracted for readability
    # ------------------------------------------------------------------

    def _check_overrides(self, snapshot: ManagerSnapshot):
        """Return a Decision if a higher-priority override applies, else None.

        Two overrides:
          - VPP active: self-drive the export window (meter-settled; Axle's own
            cloud dispatch is ignored). Returns ACTION_VPP_EXPORT.
          - Flood-prevention export already running: continue or stop based on
            the live 24h balance (managed by _continue_flood_prevention).

        The v3.x legacy "night export" branch was retired in v4.0 — an
        export_active state WITHOUT a flood_prev_target_soc falls through to
        normal evaluation (both conditions below are required); plugin.py's
        prev_export transition handler stands the stray export down on the
        resulting self-consumption decision.
        """
        if snapshot.vpp_active:
            # Don't self-drive a VPP export while export is currently disabled — a
            # post-power-cut lockout (or a storm override) forces export_enabled
            # False as a precaution, and that safety gate must win over the ~£1/kWh
            # VPP payment. Stand down to self-consumption; the window resumes
            # automatically once export is re-enabled (e.g. SOC clears the lockout
            # floor). Holding the battery here also maximises post-cut resilience.
            if not snapshot.export_enabled:
                return Decision(
                    action = ACTION_SELF_CONSUMPTION,
                    reason = "VPP event active but export currently disabled "
                             "(power-cut lockout / storm) - standing down",
                )
            # Self-drive the export window instead of standing down. Axle settle on
            # the meter reading, so exporting it ourselves counts identically — and
            # their cloud dispatch proved unreliable (no-show 10-Jun-2026, Axle
            # acknowledged a SigEnergy-API fault that "may not be resolved before the
            # next event"). We no longer wait for or hand control to Axle.
            return Decision(
                action = ACTION_VPP_EXPORT,
                reason = "VPP event active - self-driving export (Axle dispatch ignored)",
            )
        if snapshot.saving_session_active and snapshot.happy_hour_active:
            # A turn-down (export) and a happy hour (import) cannot both be right,
            # and guessing which way to push the battery is the one thing worse
            # than doing nothing. FAIL CLOSED and say so — these should never
            # co-occur (weekday evenings vs Sunday middays), so if they do,
            # something upstream is wrong and quietly picking one would hide it.
            return Decision(
                action = ACTION_SELF_CONSUMPTION,
                reason = "Saving Session AND Happy Hour both live - refusing to guess "
                         "which way to drive the battery; standing down",
            )
        if snapshot.happy_hour_active:
            # FREE electricity: import as hard as the inverter allows, up to the
            # target SOC. Note there is deliberately NO export_enabled gate here,
            # unlike the turn-down branch above — this IMPORTS, so a post-power-cut
            # lockout or storm suppression is irrelevant to it, and a storm
            # actively WANTS a full battery. Do not "harmonise" the two.
            target = self._happy_hour_target_pct(snapshot)
            kwh = happy_hour_import_kwh(
                soc_pct        = snapshot.current_soc_pct,
                capacity_kwh   = snapshot.capacity_kwh,
                target_soc_pct = target,
                charge_kw      = snapshot.inverter_max_kw,
                window_hours   = snapshot.happy_hour_hours,
            )
            if kwh > 0:
                reason = (f"Octopus Happy Hour - free electricity, importing up to "
                          f"{kwh:.1f} kWh to fill headroom "
                          f"({snapshot.current_soc_pct:.0f}% -> {target:.0f}% target)")
            else:
                # v5.112.0: STAY IN THE IMPORT when the battery is full enough.
                # Until then this handed back to self consumption, and the house
                # then ran on the battery for the rest of the free hour while the
                # grid, which was free, sat idle. Held in the import mode with the
                # battery's own discharge pinned at zero, the house runs on free
                # power until the window closes and the battery keeps every kWh.
                reason = (f"Octopus Happy Hour - battery at "
                          f"{snapshot.current_soc_pct:.0f}% against a {target:.0f}% "
                          f"target, so it takes no more; the house runs on the free "
                          f"grid power until the hour ends")
            return Decision(
                action          = ACTION_HAPPY_HOUR_IMPORT,
                reason          = reason,
                target_soc_pct  = target,
                power_watts     = int(max(0.0, snapshot.inverter_max_kw) * 1000),
            )
        if snapshot.saving_session_active:
            # STRICTLY BELOW the VPP branch above, and the ordering is the whole
            # design: Axle pays ~£1/kWh against ~7.6p/kWh here, so an overlapping
            # Axle window has already returned by the time we reach this line and
            # this branch can never take a paid VPP minute.
            if not snapshot.export_enabled:
                return Decision(
                    action = ACTION_SELF_CONSUMPTION,
                    reason = "Saving Session window but export currently disabled "
                             "(power-cut lockout / storm) - standing down",
                )
            balance = self._calculate_24h_balance(snapshot)
            reserve_pct = max(snapshot.dawn_target_pct, snapshot.health_cutoff_pct)
            kwh = saving_session_exportable_kwh(
                battery_at_dawn_kwh = balance.battery_at_dawn_kwh,
                reserve_pct         = reserve_pct,
                capacity_kwh        = snapshot.capacity_kwh,
                planned_vpp_kwh     = snapshot.vpp_today_kwh,
                export_cap_kw       = snapshot.max_export_kw,
                window_hours        = snapshot.saving_session_hours,
                # review 06-12-2026: with no forecast the engine has no verdict
                # that tomorrow is covered, and that is a refusal too. Export is
                # never sized on the stand-in average.
                import_needed       = (balance.import_needed
                                       or balance.solar_basis != SOLAR_BASIS_FORECAST),
            )
            if kwh > 0:
                # v5.106.1: WHY this branch exists, then what it pays. CliveS,
                # 15-Sep-2026: the export is for the Weekend Happy Hour token — two
                # successful Power Downs unlock one hour of free electricity — and
                # "the export amount I earn is not the reason for the export, it is
                # secondary". Octopus's own help article says the same. The cash is
                # still logged, because it is the part that can be checked against a
                # bill, but it is not the case for running the session.
                #
                # One OctoPoint is an eighth of a penny (octopus.energy/octoplus/).
                bonus_p = snapshot.saving_session_points_kwh / OCTOPOINTS_PER_PENNY
                rate_str = (
                    f"about {bonus_p + snapshot.export_rate_p:.0f}p/kWh "
                    f"({snapshot.export_rate_p:.0f}p export plus {bonus_p:.0f}p bonus), "
                    f"roughly \u00a3{kwh * (bonus_p + snapshot.export_rate_p) / 100.0:.2f}"
                    if snapshot.saving_session_points_kwh > 0 else
                    "value unknown - Octopus did not publish a points rate for it")
                return Decision(
                    action = ACTION_SAVING_SESSION,
                    reason = (f"Octopus Saving Session - exporting up to {kwh:.1f} kWh "
                              f"above baseline to win the session and its Happy Hour "
                              f"token; pays {rate_str} "
                              f"(dawn projection {balance.battery_at_dawn_kwh:.1f} kWh "
                              f"vs {reserve_pct:.0f}% reserve"
                              + (f", holding {snapshot.vpp_today_kwh:.1f} kWh for Axle"
                                 if snapshot.vpp_today_kwh > 0 else "")
                              + ")"),
                    soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
                )
            # Refusing is a real answer and worth saying, because the alternative
            # is a session that quietly does nothing and looks broken.
            return Decision(
                action = ACTION_SELF_CONSUMPTION,
                reason = ("Saving Session window, but not exporting: "
                          + (f"the solar forecast is unavailable, so {_refill_word(balance)} "
                             "cannot be shown to be covered"
                             if balance.solar_basis != SOLAR_BASIS_FORECAST else
                             f"{_refill_word(balance)} already needs a grid import"
                             if balance.import_needed else
                             f"only {balance.battery_at_dawn_kwh:.1f} kWh projected at dawn "
                             f"against a {reserve_pct:.0f}% reserve"
                             + (f" plus {snapshot.vpp_today_kwh:.1f} kWh promised to Axle"
                                if snapshot.vpp_today_kwh > 0 else ""))),
                soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
            )
        if snapshot.export_active and snapshot.flood_prev_target_soc > 0:
            balance = self._calculate_24h_balance(snapshot)
            return self._continue_flood_prevention(snapshot, balance)
        return None

    def _check_resilience_buffer(self, snapshot: ManagerSnapshot,
                                 balance: SufficiencyBalance):
        """Overnight power-cut floor — return Decision or None.

        Keeps at least dawn_target_pct in the battery so the house can ride out
        an outage for several hours. Import stops at dawn_target_pct + 2%
        (overshoot prevents cycling).

        Flat-rate tariffs (Tracker/Flexible): there is no rate benefit to
        pre-charging for tomorrow (grid passthrough is just as cheap and avoids
        the ~6% round-trip loss), so this power-cut floor is the ONE reason to
        import overnight — fire any time the battery is below it.

        TOU tariffs (Go/iGo/Flux/iFlux): the import branch (priority 4) already
        lifts the battery above this floor whenever tomorrow needs covering, so
        this branch only fills the gap it leaves — a night before a well-covered
        (e.g. sunny) day, where import_needed is False yet SOC has drifted below
        the floor. Restore it ONLY inside the cheap window so the top-up is
        bought at the night rate, never the peak/day rate. Without this, on
        Go/iGo the reserve is never guaranteed (added 05-Jul-2026).

        Agile (v5.101.0): the reserve is bought through the block planner — the
        cheapest priced block before dawn is Agile's cheap window — sized to hold
        dawn_target_pct AT DAWN rather than now, and not gated on the round-trip
        comparison. See _plan_agile_reserve. Until v5.101.0 this returned None on
        Agile, so the winter buffer did nothing there at all.

        Returns None when not applicable (unknown tariff, daytime, battery above
        the floor, or — on TOU — tomorrow already being covered or outside the
        cheap window).
        """
        tariff_key = snapshot.tariff.tariff_key
        is_flat  = tariff_key in (TARIFF_TRACKER, TARIFF_FLEXIBLE)
        is_tou   = tariff_key in (TARIFF_GO, TARIFF_IGO, TARIFF_FLUX, TARIFF_IFLUX)
        is_agile = tariff_key == TARIFF_AGILE
        if not (is_flat or is_tou or is_agile):
            return None
        if balance.is_daytime:
            return None
        if is_agile:
            return self._plan_agile_reserve(snapshot, balance)
        if snapshot.current_soc_pct >= snapshot.dawn_target_pct:
            return None
        if (snapshot.charge_stalled_pct is not None
                and self._top_up_waits(snapshot, self._full_pct(snapshot), snapshot.now)):
            return None                 # it takes no more than this

        if is_tou:
            # The import planner already lifts SOC above the floor whenever
            # tomorrow needs covering — only step in for the gap it misses.
            if balance.import_needed:
                return None
            # Buy the reserve top-up at the night rate: only inside the cheap
            # window, never the peak/day rate.
            if not snapshot.tariff.cheap_start or not snapshot.tariff.charging_end:
                return None
            now_hm = self._to_local(snapshot.now).strftime("%H:%M")
            if not self._time_in_window(now_hm, snapshot.tariff.cheap_start,
                                        snapshot.tariff.charging_end):
                return None
            # v3.13: the Flux controller's charge already holds its reserve.
            if snapshot.flux_owns_cheap_window:
                return None

        buffer_pct    = snapshot.dawn_target_pct          # default 15%, minimum 15
        buffer_target = min(buffer_pct + 2.0, self._full_pct(snapshot))  # +2% prevents cycling
        cap_kwh       = snapshot.capacity_kwh
        deficit_kwh   = (buffer_pct - snapshot.current_soc_pct) / 100.0 * cap_kwh
        rate_str      = (f"{snapshot.tariff.today_rate_p:.2f}p/kWh"
                         if snapshot.tariff.today_rate_p else "")
        context       = (f"flat rate {rate_str}" if is_flat
                         else f"cheap window {snapshot.tariff.cheap_start} to "
                              f"{snapshot.tariff.charging_end}")
        return Decision(
            action          = ACTION_START_IMPORT,
            reason          = (
                f"Resilience buffer: {snapshot.current_soc_pct:.1f}% below "
                f"{buffer_pct:.0f}% minimum - importing {deficit_kwh:.1f} kWh "
                f"to {buffer_target:.0f}% for power-cut protection "
                f"({context}, solar recharges from dawn)"
            ),
            power_watts     = 10000,
            target_soc_pct  = buffer_target,
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
            import_purpose  = "reserve",
        )

    @staticmethod
    def _agile_reserve_shortfall_kwh(snapshot: ManagerSnapshot,
                                     balance: SufficiencyBalance) -> float:
        """kWh the battery must GAIN tonight to still hold dawn_target_pct at dawn.

        The flat-tariff buffer tops up to the floor NOW and re-fires whenever SOC
        drops under it again, which on a flat rate costs nothing extra. On Agile
        every top-up is one cheap block, so the block has to carry the drain
        between its end and dawn as well — hence the dawn projection the balance
        already makes (battery_at_dawn_kwh), not the SOC now.
        """
        reserve_kwh = snapshot.dawn_target_pct / 100.0 * snapshot.capacity_kwh
        return max(0.0, reserve_kwh - balance.battery_at_dawn_kwh)

    @staticmethod
    def _target_for(snapshot: ManagerSnapshot, gain_kwh: float) -> float:
        """Executor target SOC for a charge that adds gain_kwh now (+2% anti-cycling)."""
        battery_kwh = snapshot.current_soc_pct / 100.0 * snapshot.capacity_kwh
        return min(BatteryManager._full_pct(snapshot),
                   (battery_kwh + gain_kwh) / max(1.0, snapshot.capacity_kwh) * 100.0 + 2.0)

    @staticmethod
    def _full_pct(snapshot: ManagerSnapshot) -> float:
        """As full as a charge can make the battery: 98%, or where it stopped taking one."""
        stalled = snapshot.charge_stalled_pct
        return FULL_BATTERY_PCT if stalled is None else min(FULL_BATTERY_PCT, float(stalled))

    def _top_up_waits(self, snapshot: ManagerSnapshot, target_soc: float, when: datetime,
                      last_chance: bool = False) -> bool:
        """True when the charge is only a top-up of a full battery, and too small to begin.

        A dull day is short by more than the battery holds, so a charge that ended at 98%
        was wanted again as soon as the battery read a tenth of a per cent less.
        """
        if target_soc < self._full_pct(snapshot):
            return False
        least = AGILE_TOP_UP_KWH / 2.0 if snapshot.import_pending else AGILE_TOP_UP_KWH
        if last_chance:
            least = LAST_TOP_UP_KWH
        return self._room_at(snapshot, target_soc, when) < least

    def _full_words(self, snapshot: ManagerSnapshot) -> str:
        return (f"the battery is at {snapshot.current_soc_pct:.0f}%. A charge stops at "
                f"{self._full_pct(snapshot):.0f}%, so it is topped up when it has room for "
                f"{AGILE_TOP_UP_KWH:.0f} kWh")

    def _plan_agile_reserve(self, snapshot: ManagerSnapshot,
                            balance: SufficiencyBalance):
        """The power-cut reserve on Agile (v5.101.0): the cheapest block, ungated.

        None when tomorrow needs an import anyway (the import branch then buys
        the larger of the deficit and the reserve in one block — see
        _plan_agile_import_with_reserve), when the projection already holds the
        reserve, or when the shortfall is under MIN_IMPORT_KWH. Otherwise a
        block-planned import sized to hold dawn_target_pct at dawn. Not gated on
        the round-trip comparison: resilience is not arbitrage, and the flat and
        TOU branches never priced it either.
        """
        if balance.import_needed:
            return None
        short      = self._agile_reserve_shortfall_kwh(snapshot, balance)
        short_grid = short / max(0.01, snapshot.efficiency)
        if short_grid < MIN_IMPORT_KWH:
            return None
        reserve_balance = replace(balance, import_kwh=round(short, 2),
                                  import_kwh_grid=round(short_grid, 2), import_needed=True)
        return self._plan_agile_import(snapshot, reserve_balance,
                                       self._target_for(snapshot, short), purpose="reserve")

    def _plan_agile_import_with_reserve(self, snapshot: ManagerSnapshot,
                                        balance: SufficiencyBalance,
                                        target_soc: float) -> Decision:
        """Agile import branch (v5.101.0): the larger of tomorrow's deficit and the
        reserve shortfall, in ONE block. If the round-trip gate turns the deficit
        down, the reserve is bought on its own regardless — the gate is about
        arbitrage and the reserve is not.

        For the rest of today (3.21) the two have different deadlines: the reserve has
        to be in by dawn and the rest by 4pm. One block does for both when it starts
        before dawn and is big enough. Otherwise the reserve is bought alone, and the
        rest waits for its own cheapest hour. Past dawn there is tonight for tomorrow's
        reserve.
        """
        short      = self._agile_reserve_shortfall_kwh(snapshot, balance)
        short_grid = short / max(0.01, snapshot.efficiency)
        if balance.rest_of_today:
            decision = self._plan_agile_import(snapshot, balance, target_soc)
            if not balance.refill_is_today or short_grid < MIN_IMPORT_KWH:
                return decision
            starts = (snapshot.now if decision.action == ACTION_START_IMPORT
                      else decision.scheduled_time)
            if starts is not None and starts < balance.dawn_dt and balance.import_kwh >= short:
                return decision
            return self._plan_agile_import(
                snapshot, replace(balance, import_kwh=round(short, 2),
                                  import_kwh_grid=round(short_grid, 2)),
                self._target_for(snapshot, short), purpose="reserve")
        combined, combined_target = balance, target_soc
        if short > balance.import_kwh:
            combined        = replace(balance, import_kwh=round(short, 2),
                                      import_kwh_grid=round(short_grid, 2))
            combined_target = self._target_for(snapshot, short)
        decision = self._plan_agile_import(snapshot, combined, combined_target)
        if decision.import_waits:
            return decision
        declined = decision.action == ACTION_SELF_CONSUMPTION and not decision.import_held
        if declined and short_grid >= MIN_IMPORT_KWH:
            reserve_balance = replace(balance, import_kwh=round(short, 2),
                                      import_kwh_grid=round(short_grid, 2))
            return self._plan_agile_import(snapshot, reserve_balance,
                                           self._target_for(snapshot, short),
                                           purpose="reserve")
        return decision

    # ================================================================
    # 24-Hour Sufficiency Check
    # ================================================================

    def _calculate_24h_balance(self, snapshot: ManagerSnapshot) -> SufficiencyBalance:
        """Calculate 24-hour energy balance and determine import/export eligibility.

        Two key outputs:
          surplus_kwh   — battery + remaining_solar - need_24h
                          Positive means we have more than 24h needs → export eligible
          import_needed — True if battery_at_dawn + refill-day solar < refill-day need
                          Need to import tonight to survive the day the next dawn
                          falls on: tomorrow before local midnight, today after it.
                          Never True on an unknown forecast with no weekly mean.

        Dawn is the next one after now: see next_dawn.
        Dusk is the last P50 slot >= SOLAR_DUSK_THRESHOLD_WH today.
        """
        cap_kwh         = snapshot.capacity_kwh
        current_soc_kwh = snapshot.current_soc_pct / 100.0 * cap_kwh
        health_floor    = snapshot.health_cutoff_pct / 100.0 * cap_kwh
        now             = snapshot.now

        # ── Local time for day-of-week ──────────────────────────────────────
        # Shared _to_london (see the top of this module): zoneinfo first, pytz
        # second, and dt returned unchanged only if neither is reachable.
        local_now = _to_london(now)

        today_str = local_now.date().strftime("%Y-%m-%d")

        # ── Daily consumption estimate (today and tomorrow) ─────────────────
        day_of_week       = local_now.weekday()       # 0=Mon … 5=Sat, 6=Sun
        need_24h_kwh      = need_for_weekday(snapshot, day_of_week)
        whole_day_kwh     = need_24h_kwh

        tomorrow_date     = local_now.date() + timedelta(days=1)
        tomorrow_weekday  = tomorrow_date.weekday()
        tomorrow_need_kwh = need_for_weekday(snapshot, tomorrow_weekday)

        dawn_dt = self.next_dawn(now, local_now, snapshot.dawn_times, snapshot.forecast_p50)

        hours_to_dawn  = max(0.0, (dawn_dt - now).total_seconds() / 3600.0)
        overnight_kwh  = self._estimate_consumption_until(
            now, dawn_dt, snapshot.consumption_profile,
            snapshot.day_profiles
        )

        # ── Daytime / dusk detection ────────────────────────────────────────
        today_p50      = {k: v for k, v in snapshot.forecast_p50.items()
                          if k.startswith(today_str)}
        today_dawn_dt  = snapshot.dawn_times.get(today_str)

        # Find dusk = last P50 slot START with meaningful PV
        dusk_hour_naive = None
        for key in sorted(today_p50.keys(), reverse=True):
            if today_p50[key] >= SOLAR_DUSK_THRESHOLD_WH:
                try:
                    dusk_hour_naive = datetime.strptime(key, "%Y-%m-%d %H:%M:%S")
                    break
                except ValueError:
                    continue

        # dusk_dt = end of the last meaningful solar hour (start + 1h), tz-aware
        dusk_dt = None
        if dusk_hour_naive is not None:
            # The naive dusk time is Europe/London wall-clock, so stamping it UTC
            # directly runs an hour late in BST (extending is_daytime and
            # hours_to_dusk by an hour). _london_localise picks the right call
            # for whichever tz library is present; the UTC stamp is the last
            # resort only when no tz database exists at all.
            _dusk_naive = dusk_hour_naive + timedelta(hours=1)
            dusk_dt = _london_localise(_dusk_naive)
            if dusk_dt is None:
                dusk_dt = _dusk_naive.replace(tzinfo=timezone.utc)

        is_daytime = (
            today_dawn_dt is not None
            and dusk_dt is not None
            and now >= today_dawn_dt
            and now < dusk_dt
        )

        hours_to_dusk = 0.0
        if is_daytime and dusk_dt is not None:
            hours_to_dusk = max(0.5, (dusk_dt - now).total_seconds() / 3600.0)

        # Profile slot for the end of daytime (used in charge cap calculation)
        # Formula matches old _check_solar_overflow: dusk_hour_start * 2 + 2
        dusk_slot = min(dusk_hour_naive.hour * 2 + 2, 48) if dusk_hour_naive else 48

        # ── Remaining solar (now → dusk, bias-corrected) ────────────────────
        remaining_solar_kwh = 0.0
        if is_daytime and today_p50 and dusk_hour_naive is not None:
            remaining_solar_kwh = self._forecast_solar_kwh(
                snapshot, local_now, dusk_hour_naive + timedelta(hours=1))

        # ── 24h surplus (export eligibility) ───────────────────────────────
        # DELIBERATELY CONSERVATIVE (owner decision, 02-07-2026, closing the
        # 26-Jun deferred item): need_24h is the full-calendar-day figure while
        # the solar term spans only now->dusk — tomorrow-morning solar inside
        # the true next-24h window is NOT counted. Evening evaluations
        # therefore understate surplus and suppress marginal export
        # eligibility, which errs in the KPI-safe direction (keep kWh in the
        # battery over 12p export). The precise alternative (rolling-window
        # need via _estimate_consumption_until + tomorrow's pre-noon solar)
        # was considered and declined: it leans on the overnight forecast for
        # tonight's export decision. Pinned by
        # test_surplus_is_conservative_no_tomorrow_solar.
        # v5.90.0: need today = what the house has ACTUALLY used so far plus the
        # profile's remainder of the day, scaled to today's day-type figure. The
        # old form charged the whole day's figure against a part-day supply
        # whatever had already happened. Falls back to that whenever the
        # measurement is unknown or partial (a boundary the plugin missed).
        need_today_used_kwh = None
        need_today_measured = False
        _profile = profile_for_weekday(snapshot, day_of_week) or []
        if (snapshot.home_today_kwh is not None and not snapshot.home_today_partial
                and len(_profile) == 48 and sum(_profile) > 0.0):
            _slot = local_now.hour * 2 + (1 if local_now.minute >= 30 else 0)
            _remaining_fraction = sum(_profile[_slot:48]) / sum(_profile)
            need_today_used_kwh = max(0.0, float(snapshot.home_today_kwh))
            need_24h_kwh        = need_today_used_kwh + _remaining_fraction * need_24h_kwh
            need_today_measured = True

        surplus_kwh = current_soc_kwh + remaining_solar_kwh - need_24h_kwh

        # ── Home consumption from now to dusk (for solar overflow charge cap) ─
        now_slot = local_now.hour * 2 + (1 if local_now.minute >= 30 else 0)
        _today_profile = profile_for_weekday(snapshot, day_of_week) or []
        if is_daytime and len(_today_profile) == 48:
            remaining_home_to_dusk_kwh = sum(_today_profile[now_slot:dusk_slot])
        elif is_daytime:
            remaining_home_to_dusk_kwh = 0.225 * hours_to_dusk * 2   # ~10 kWh/day flat
        else:
            remaining_home_to_dusk_kwh = 0.0

        # ── Battery at dawn ─────────────────────────────────────────────────
        if is_daytime:
            # Remaining solar net of home load, in BOTH directions (v3.13). It used to
            # be max(0, solar - home): a sunny afternoon charged the battery, but a dull
            # one where the house outran the panels drained nothing, so the dawn
            # projection kept kWh the house had already spent by dusk. Found on the
            # dull 26-Sep-2026 (solar tracking 0.6 of forecast from late morning).
            net_to_battery  = remaining_solar_kwh - remaining_home_to_dusk_kwh
            battery_at_dusk = min(cap_kwh, max(health_floor, current_soc_kwh + net_to_battery))

            # Overnight drain from dusk to dawn
            if dusk_dt is not None:
                drain_dusk_to_dawn = self._estimate_consumption_until(
                    dusk_dt, dawn_dt, snapshot.consumption_profile,
                    snapshot.day_profiles
                )
            else:
                drain_dusk_to_dawn = overnight_kwh

            dawn_projection = battery_at_dusk - drain_dusk_to_dawn
        else:
            # Nighttime: straightforward drain from now to dawn
            dawn_projection = current_soc_kwh - overnight_kwh
        # battery_at_dawn is the physical figure, held at the health floor.
        # dawn_projection is the sum before that hold: it can run under the reserve
        # and under the floor, and by how much is what drawn_before_dawn_kwh reads.
        battery_at_dawn = max(health_floor, dawn_projection)

        # ── The refill day: import check ────────────────────────────────────
        # review 06-12-2026 (finding 3). The battery is projected to the NEXT dawn,
        # so the day it must then cover is the day that dawn falls on: tomorrow
        # before local midnight, TODAY after it. This used tomorrow's forecast and
        # need at every hour, so at 03:00 the charge was sized against the day
        # after the one about to start. _refill_day_view owns which day it is (it
        # has since the 21-May-2026 flood fix); the pair is taken from it here so
        # the import check and the flood gate cannot pick different days.
        _calendar_tomorrow = self._forecast_day_kwh(snapshot, tomorrow_date)
        _view = SufficiencyBalance(
            need_24h_kwh       = need_24h_kwh,
            tomorrow_solar_kwh = (_calendar_tomorrow
                                  if _calendar_tomorrow is not None else 0.0),
            tomorrow_need_kwh  = tomorrow_need_kwh,
            dawn_dt            = dawn_dt,
        )
        tomorrow_solar_kwh, tomorrow_need_kwh, _vpp = self._refill_day_view(
            snapshot, _view)
        refill_is_today = self._refill_day_label(snapshot, _view) == "Today"
        refill_date     = local_now.date() if refill_is_today else tomorrow_date

        # review 06-12-2026 (finding 4). An unknown forecast is not a forecast of
        # zero sun. The empty forecast a failed fetch leaves behind used to be read
        # as 0.0 kWh, which made the import the whole of the day's need. With no
        # forecast for the refill day the import check uses the last week's
        # measured mean, and with no mean either it plans nothing: import_needed
        # stays False, the reserve and the cheap-window minimum are still bought by
        # their own branches, and every export gate treats the day as unknown.
        solar_basis, solar_used_kwh = self._sun_to_plan_on(
            snapshot, refill_date, tomorrow_solar_kwh)

        # review 06-12-2026 (finding 29). The house stops drawing the battery at the
        # discharge reserve, so what sits under it at dawn is not there to be used.
        # It was counted as available, which understated the shortfall by up to the
        # whole reserve (about 5 kWh at 15%). battery_at_dawn keeps the health
        # floor as its physical clamp; only the part above the reserve is spent.
        reserve_kwh = (max(snapshot.health_cutoff_pct, snapshot.reserve_floor_pct)
                       / 100.0 * cap_kwh)
        available_tomorrow_kwh = max(0.0, battery_at_dawn - reserve_kwh) + solar_used_kwh
        rest_of_today          = False
        if (snapshot.tariff.tariff_key == TARIFF_AGILE
                and AGILE_MORNING_HOUR <= local_now.hour < AGILE_PEAK_HOUR):
            # 3.21 (24-12-2026). The day's whole need counts what the house has used
            # since midnight, and the battery at dawn has lost what it uses until then,
            # so at 11am on a dull day (dawn: noon) most of the day was counted twice
            # and the charge was a whole day too big, bought at the morning's price.
            # From now to midnight each unit is counted once. It is asked until 4pm and
            # not until dawn, or a charge queued for 1pm is dropped at noon, and today
            # comes before tomorrow: it is today that has the evening peak still in it.
            # The level kept back is the power-cut reserve where that is the higher.
            _basis, _sun = self._sun_left_today(snapshot, local_now, today_p50)
            _kept  = max(reserve_kwh, snapshot.dawn_target_pct / 100.0 * cap_kwh)
            _need  = self._need_left_today(whole_day_kwh, _profile, local_now)
            _avail = max(0.0, current_soc_kwh - _kept) + _sun
            _short = (_need - _avail) / max(0.01, snapshot.efficiency)
            # Not import_pending's lower limit: that is as true of a charge queued for
            # tonight, and the two plans then took turns, a minute each, until 4pm.
            rest_of_today = refill_is_today or (
                _basis != SOLAR_BASIS_UNKNOWN and _short >= MIN_IMPORT_KWH)
            if rest_of_today:
                solar_basis, solar_used_kwh = _basis, _sun
                tomorrow_need_kwh, available_tomorrow_kwh = _need, _avail
        import_kwh             = max(0.0, tomorrow_need_kwh - available_tomorrow_kwh)
        import_kwh_grid        = import_kwh / max(0.01, snapshot.efficiency)
        # review 06-12-2026 (batch C audit). The clamp above is right for the DAY:
        # with nothing bought the battery stops at the reserve, the grid carries
        # the house for the rest of the night, and the day starts with nothing
        # above the reserve. It is not the whole of what a CHARGE has to be. A
        # charge bought now sits in the battery while the house is still drawing
        # on it, so the house takes out of the charge what the grid would have
        # carried: the amount the projection runs under the reserve. Left out, the
        # level wanted depended on the SOC it was asked at (78% at 19%, 84% at 30%
        # on the same night) and the cheap-window charge, which asks every tick,
        # climbed to the higher figure in steps. It is kept apart from import_kwh
        # so that it can never turn a day that is not short into an import.
        drawn_before_dawn_kwh  = (0.0 if rest_of_today
                                  else max(0.0, reserve_kwh - dawn_projection))
        # v3.12 hysteresis: MIN_IMPORT_KWH to START a plan, any shortfall at all to
        # KEEP one. A plan already running or queued only lets go once the
        # shortfall is genuinely gone, so a 1.6 -> 0.4 kWh wobble in the forecast
        # no longer switches it off and back on six minutes later.
        if solar_basis == SOLAR_BASIS_UNKNOWN:
            import_kwh = import_kwh_grid = 0.0
            import_needed = False
        elif snapshot.import_pending:
            import_needed = import_kwh_grid > 0.0
        else:
            import_needed = import_kwh_grid >= MIN_IMPORT_KWH

        return SufficiencyBalance(
            battery_kwh              = round(current_soc_kwh, 2),
            remaining_solar_kwh      = round(remaining_solar_kwh, 2),
            remaining_home_to_dusk_kwh = round(remaining_home_to_dusk_kwh, 2),
            is_daytime               = is_daytime,
            dusk_dt                  = dusk_dt,
            dusk_slot                = dusk_slot,
            hours_to_dusk            = round(hours_to_dusk, 1),
            need_24h_kwh             = round(need_24h_kwh, 1),
            surplus_kwh              = round(surplus_kwh, 2),
            battery_at_dawn_kwh      = round(battery_at_dawn, 2),
            tomorrow_solar_kwh       = round(tomorrow_solar_kwh, 2),
            available_tomorrow_kwh   = round(available_tomorrow_kwh, 2),
            tomorrow_need_kwh        = round(tomorrow_need_kwh, 1),
            import_kwh               = round(import_kwh, 2),
            import_kwh_grid          = round(import_kwh_grid, 2),
            import_needed            = import_needed,
            dawn_dt                  = dawn_dt,
            hours_to_dawn            = round(hours_to_dawn, 1),
            expected_overnight_kwh   = round(overnight_kwh, 2),
            pv_tracking_factor       = round(float(snapshot.pv_tracking_factor or 1.0), 3),
            need_today_used_kwh      = (round(need_today_used_kwh, 2)
                                        if need_today_used_kwh is not None else None),
            need_today_measured      = need_today_measured,
            refill_is_today          = refill_is_today,
            drawn_before_dawn_kwh    = round(drawn_before_dawn_kwh, 2),
            rest_of_today            = rest_of_today,
            solar_basis              = solar_basis,
            solar_used_kwh           = round(solar_used_kwh, 2),
        )

    @staticmethod
    def _use_left_today(day_kwh: float, profile: List[float],
                        local_now: datetime) -> Dict[int, float]:
        """The house's use in each half-hour from now to midnight (kWh), by its number.

        The one in progress counts for the minutes it has left: counted whole, the
        shortfall climbed through each half-hour and fell back at the end of it, and a
        plan near its limit went on and off with it. Empty with no profile to go by.
        """
        if len(profile) != 48 or sum(profile) <= 0.0:
            return {}
        now_slot = local_now.hour * 2 + local_now.minute // 30
        scale    = day_kwh / sum(profile)
        out      = {slot: max(0.0, profile[slot]) * scale for slot in range(now_slot, 48)}
        out[now_slot] *= (30 - local_now.minute % 30) / 30.0
        return out

    @classmethod
    def _need_left_today(cls, day_kwh: float, profile: List[float],
                         local_now: datetime) -> float:
        """What the house will use from now to midnight: the profile's share of the
        day's figure, or the clock's where there is no profile."""
        left = cls._use_left_today(day_kwh, profile, local_now)
        if left:
            return sum(left.values())
        return day_kwh * (24.0 - local_now.hour - local_now.minute / 60.0) / 24.0

    def _sun_to_plan_on(self, snapshot: ManagerSnapshot, date, forecast_kwh: float):
        """(basis, kWh) of sun to count on for a whole day: forecast_kwh where there is
        a forecast for it, else the last week's mean, else nothing known."""
        if snapshot.forecast_valid and self._forecast_day_kwh(snapshot, date) is not None:
            return SOLAR_BASIS_FORECAST, forecast_kwh
        try:
            mean = (None if snapshot.recent_pv_mean_kwh is None
                    else float(snapshot.recent_pv_mean_kwh))
        except (TypeError, ValueError):
            mean = None
        if mean is None or not math.isfinite(mean) or mean < 0.0:
            return SOLAR_BASIS_UNKNOWN, 0.0
        # A partial fetch still says something: scaled up to all the arrays it is an
        # estimate of the day, and a dull day it has seen must not be planned on a
        # sunny week's mean. The lower one wins.
        scaled = self._partial_forecast_day_kwh(snapshot, date)
        return SOLAR_BASIS_AVERAGE, mean if scaled is None else min(mean, scaled)

    def _sun_left_today(self, snapshot: ManagerSnapshot, local_now: datetime,
                        today_p50: Dict[str, float]):
        """(basis, kWh) of the sun still to come today.

        With no hourly forecast to add up, it is the day's figure times the share of
        6am to 6pm that is left, which is right at noon and near enough about it.
        """
        midnight = datetime(local_now.year, local_now.month, local_now.day) + timedelta(days=1)
        by_hour  = self._forecast_solar_kwh(snapshot, local_now, midnight) if today_p50 else None
        basis, kwh = self._sun_to_plan_on(
            snapshot, local_now.date(),
            by_hour if by_hour is not None else snapshot.corrected_today_kwh)
        if basis == SOLAR_BASIS_FORECAST and by_hour is not None:
            return basis, kwh
        share = (18.0 - local_now.hour - local_now.minute / 60.0) / 12.0
        return basis, float(kwh or 0.0) * min(1.0, max(0.0, share))

    # ================================================================
    # Solar Helper
    # ================================================================

    @classmethod
    def next_dawn(cls, now: datetime, local_now: datetime, dawn_times: Dict[str, datetime],
                  hourly: Dict[str, float]) -> datetime:
        """The next time after `now` at which the sun takes over from the battery.

        dawn_times has each day's first hour of useful sun (500 Wh or more), keyed by
        LOCAL date, so the scan starts from local_now.date() and not the UTC date, which
        is a day behind from midnight to 1am in summer. `hourly` is the forecast's
        hour-by-hour figures for its own today, wanted only for which day that is.

        v3.20 (24-12-2026): a day too dull to have such an hour has no entry, and it was
        skipped. The night then ran on to the day after, and the day in between was not
        planned for at all: neither its need nor its sun. On a forecast about the line
        each refresh put the day in or took it out, and the battery at dawn went from 28
        to 7 kWh and back five times in one morning. So a day the forecast covers always
        has a dawn, and no dawn is later than LATEST_DAWN_HOUR. Such a day now runs to
        noon whether its best hour is a little under the line or a little over it.

        A day is covered when it is the forecast's own today or tomorrow. With no dawn and
        no day covered there is no forecast, and _fallback_dawn stands in.
        """
        named = {str(key)[:10] for key in hourly}
        for days in range(3):
            date   = local_now.date() + timedelta(days=days)
            day    = date.strftime("%Y-%m-%d")
            before = (date - timedelta(days=1)).strftime("%Y-%m-%d")
            dawn   = dawn_times.get(day)
            if dawn is None and day not in named and before not in named:
                continue
            latest = cls._local_hour(date, LATEST_DAWN_HOUR, now, local_now)
            dawn   = latest if dawn is None else min(dawn, latest)
            if dawn > now:
                return dawn
        return cls._fallback_dawn(now, local_now)

    @staticmethod
    def _local_hour(date, hour: int, now: datetime, local_now: datetime) -> datetime:
        """`hour` o'clock London time on `date`, in a form that compares with `now`."""
        naive = datetime(date.year, date.month, date.day, hour)
        if now.tzinfo is None:                 # a naive clock is already local
            return naive
        aware = _london_localise(naive)
        if aware is None:                      # no zone database: keep the wall clock
            aware = naive.replace(tzinfo=local_now.tzinfo or now.tzinfo)
        return aware

    @classmethod
    def _fallback_dawn(cls, now: datetime, local_now: datetime) -> datetime:
        """The next 07:00 London time after `now`, for when no dawn time is known.

        review 06-12-2026 (finding 30). This was 07:00 on the NEXT calendar day in
        the zone of `now` (UTC), so at 03:00 the "night" ran about 28 hours and the
        projection fell to the floor. Before 07:00 local the next dawn is today's.
        """
        date = local_now.date()
        if local_now.hour >= 7:
            date += timedelta(days=1)
        return cls._local_hour(date, 7, now, local_now)

    @classmethod
    def _partial_forecast_day_kwh(cls, snapshot: ManagerSnapshot, day) -> Optional[float]:
        """A partial forecast's total for `day`, scaled up to every array (kWh).

        None unless the forecast held is a partial fetch (some arrays answered,
        not all) that covers `day`. No array at all is no information, and so is
        a figure that is missing, negative or not a number.
        """
        try:
            ok    = int(snapshot.forecast_arrays_ok)
            total = int(snapshot.forecast_arrays_total)
        except (TypeError, ValueError):
            return None
        if ok <= 0 or total <= ok:
            return None
        part = cls._forecast_day_kwh(snapshot, day)
        try:
            part = None if part is None else float(part)
        except (TypeError, ValueError):
            return None
        if part is None or not math.isfinite(part) or part < 0.0:
            return None
        return part * total / ok

    @staticmethod
    def _forecast_day_kwh(snapshot: ManagerSnapshot, day) -> Optional[float]:
        """The corrected forecast total for local date `day` (kWh), or None when
        the forecast held does not cover that day.

        review 06-12-2026. corrected_today_kwh is for snapshot.forecast_date and
        corrected_tomorrow_kwh for the day after it. Between local midnight and the
        first fetch of the new day the forecast still describes yesterday, so
        today's figure is then its "tomorrow". The one owner of "which total
        belongs to which date". forecast_date "" (older harnesses) is taken as
        today's local date.
        """
        fc_day = _to_london(snapshot.now).date()
        if snapshot.forecast_date:
            try:
                fc_day = datetime.strptime(str(snapshot.forecast_date), "%Y-%m-%d").date()
            except ValueError:
                return None
        if day == fc_day:
            return snapshot.corrected_today_kwh
        if day == fc_day + timedelta(days=1):
            return snapshot.corrected_tomorrow_kwh
        return None

    @staticmethod
    def _forecast_solar_kwh(snapshot: ManagerSnapshot, local_now: datetime,
                            end_local_naive: datetime) -> float:
        """Corrected P50 solar from now to `end_local_naive` (today only), in kWh.

        Hourly buckets whose START falls in [this hour, end). The one owner of that
        sum: the 24h balance asks it for now -> dusk and the peak top-up for now ->
        the start of the peak, so the two can never correct the forecast differently.
        """
        today_str = local_now.date().strftime("%Y-%m-%d")
        now_naive = local_now.replace(tzinfo=None)
        now_hour  = now_naive.replace(minute=0, second=0, microsecond=0)
        total_kwh = 0.0
        for key, wh in snapshot.forecast_p50.items():
            if not key.startswith(today_str):
                continue
            try:
                key_dt = datetime.strptime(key, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if now_hour <= key_dt < end_local_naive:
                # Pro-rate the current hour by minutes remaining — late in the hour
                # most of its energy has already been generated and is either
                # consumed or banked in current_soc_pct, so counting the full slot
                # double-counts it in surplus_kwh and battery_at_dawn.
                if key_dt == now_hour:
                    wh *= max(0.0, (60 - now_naive.minute) / 60.0)
                total_kwh += wh / 1000.0
        # Per-day band, NOT the global scalar — see bias_factor_today on the
        # snapshot. These buckets are the same _hourly_p50_today the dashboard
        # scales by biasFactorToday, so this is the codebase's own convention.
        total_kwh *= snapshot.bias_factor_today
        # v5.90.0: the day's own evidence. Computed plugin-side from measured PV
        # against the forecast for the same elapsed hours (unclipped minutes only),
        # damped and clamped — see pv_tracking_factor(). Neutral (1.0) until enough
        # of the day has passed to judge.
        total_kwh *= float(snapshot.pv_tracking_factor or 1.0)
        return total_kwh

    # ================================================================
    # Consumption Helper
    # ================================================================

    def _estimate_consumption_until(
        self,
        now: datetime,
        target: datetime,
        profile: List[float],
        day_profiles: Optional[Dict[int, List[float]]] = None,
    ) -> float:
        """Sum expected consumption from now until target using 48-slot profile.

        Args:
            now:            Current datetime
            target:         Target datetime (dawn / dusk)
            profile:        48-slot half-hourly profile (kWh per slot)
            day_profiles:   5.118.0/5.119.0 — {weekday: 48 slots} for the days
                            with a measured curve of their own, used for any
                            half-hour that falls on that local weekday. A day
                            absent or not 48 long uses `profile`, as it always did.

        Returns:
            Expected consumption in kWh
        """
        if not profile or len(profile) != 48:
            # Default: 0.45 kWh/hour overnight
            hours = (target - now).total_seconds() / 3600.0
            return max(0.0, hours * 0.45)

        total_kwh = 0.0
        cursor    = now

        while cursor < target:
            slot_start = cursor.replace(minute=0 if cursor.minute < 30 else 30,
                                         second=0, microsecond=0)
            slot_end   = slot_start + timedelta(minutes=30)

            # How much of this 30-min slot falls within [cursor, target]?
            effective_start = max(cursor, slot_start)
            effective_end   = min(target, slot_end)
            fraction        = (effective_end - effective_start).total_seconds() / 1800.0
            fraction        = max(0.0, min(1.0, fraction))

            if fraction > 0:
                # The 48-slot profile is indexed by LOCAL (Europe/London) half-hour,
                # but `cursor` is UTC — index by local time or we read the wrong slot
                # (two slots off in BST). London is always a whole-hour offset from
                # UTC, so the slot boundaries still align; only the index must shift.
                local_cursor = self._to_local(cursor)
                slot_idx   = local_cursor.hour * 2 + (1 if local_cursor.minute >= 30 else 0)
                slot_idx   = max(0, min(47, slot_idx))
                day_prof   = _day_curve(day_profiles, local_cursor.weekday()) or profile
                total_kwh += day_prof[slot_idx] * fraction

            cursor = slot_end

        return max(0.0, total_kwh)

    # ================================================================
    # Import Planning
    # ================================================================

    def _plan_import(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> Decision:
        """Determine when and how much to import to ensure tomorrow is covered.

        Never imports for profit — only to cover a genuine tomorrow shortfall.
        Uses cheapest available time window for the active tariff.
        """
        tariff     = snapshot.tariff
        target_soc = min(self._household_import_target(snapshot, balance),
                         self._full_pct(snapshot))

        # Defensive guard: battery already above target → no import needed.
        # Can occur if viability and snapshot are inconsistent (e.g. forecast race).
        if snapshot.current_soc_pct >= target_soc:
            return Decision(
                action          = ACTION_SELF_CONSUMPTION,
                reason          = (
                    f"Import target {target_soc:.0f}% already met "
                    f"({snapshot.current_soc_pct:.1f}% SOC) - no import needed"
                ),
                dawn_viable     = True,
                soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
            )

        # Tariff-specific import timing.
        #
        # Which of these run here (06-12-2026): the house is on Octopus Flux and
        # is staying on it, so _plan_tou_import is the live one. The Tracker,
        # Agile and Flexible planners below are reached only when the account
        # itself is on one of those tariffs, or when the "tariffOverride"
        # setting forces one; neither is so today, and Go would come only with
        # an electric car. They are kept, with their tests, because that
        # setting can still select them. They are not unused code to delete.
        if tariff.tariff_key in (TARIFF_GO, TARIFF_FLUX, TARIFF_IGO, TARIFF_IFLUX):
            return self._plan_tou_import(snapshot, balance, target_soc)

        if tariff.tariff_key == TARIFF_TRACKER:
            return self._plan_tracker_import(snapshot, balance, target_soc)

        if tariff.tariff_key == TARIFF_AGILE:
            return self._plan_agile_import_with_reserve(snapshot, balance, target_soc)

        if tariff.tariff_key == TARIFF_FLEXIBLE:
            return self._plan_flexible_import(snapshot, balance, target_soc)

        # Unknown tariff — HOLD (v5.100.0; was "import now at half inverter power").
        # There is no price to buy at, so passthrough is the honest baseline;
        # _classify_tariff_code has already warned, naming the product code to add
        # to TARIFF_PRODUCT_PREFIXES. Before the first Octopus read there is no
        # tariff at all, which is a different thing to report (5.134.1).
        if not tariff.tariff_fetched:
            return self._hold_import(
                balance, "the Octopus tariff has not been read yet")
        return self._hold_import(
            balance, f"the tariff '{tariff.tariff_key}' is not recognised")

    @staticmethod
    def _household_import_target(snapshot: ManagerSnapshot,
                                 balance: SufficiencyBalance) -> float:
        """Target SOC: current SOC + the day's shortfall + what the house takes
        back out of the charge before dawn (drawn_before_dawn_kwh: 0.0 on a night
        whose dawn projection is above the reserve, where the shortfall already
        allows for the night's drain). +2% safety buffer; capped at 98% to
        preserve solar headroom at sunrise.

        The result does not depend on the SOC now: it is the reserve, the house's
        use from now to dawn, and the day's need less its sun. A worked case with
        every term is in tests/suite/test_review_2026_12_06_unknown.py
        (TestTheChargeCarriesWhatTheHouseTakesBackBeforeDawn)."""
        battery_kwh = snapshot.current_soc_pct / 100.0 * snapshot.capacity_kwh
        target_kwh  = (battery_kwh + balance.import_kwh
                       + max(0.0, float(balance.drawn_before_dawn_kwh or 0.0)))
        return min(FULL_BATTERY_PCT, target_kwh / max(1.0, snapshot.capacity_kwh) * 100.0 + 2.0)

    def _check_cheap_window_fallback(self, snapshot: ManagerSnapshot,
                                     balance: SufficiencyBalance) -> Optional[Decision]:
        """The Flux cheap window, run by the manager when Flux is not running it (3.15).

        Flux owns 02:00-04:58 whenever it can plan. When it cannot (1-Oct-2026: no
        October export price published) this does what Flux would have done, short of
        trading: charge to the highest of the agreed minimum, tomorrow's household
        target and the power-cut floor, and hold the battery there until 04:58 with
        the house on the cheap grid. It never buys to sell at the peak — that needs the
        export price Flux was missing.

        The decision is a START_IMPORT on every tick of the window, holding included,
        with import_purpose CHEAP_WINDOW_PURPOSE; plugin.py stops the charging with the
        hardware cutoff and ends the import at 04:58, never at the target.
        """
        tariff = snapshot.tariff
        if tariff.tariff_key != TARIFF_FLUX or snapshot.flux_owns_cheap_window:
            return None
        if not tariff.cheap_start or not tariff.charging_end:
            return None
        now_hm = self._to_local(snapshot.now).strftime("%H:%M")
        if not self._time_in_window(now_hm, tariff.cheap_start, tariff.charging_end):
            return None
        soc   = snapshot.current_soc_pct
        wants = []                       # (level, why) — the highest one is bought
        floor = float(snapshot.cheap_window_min_pct or 0.0)
        if floor > 0:
            wants.append((floor, f"the {floor:.0f}% minimum"))
        if balance.import_needed:
            # The charge is bigger than the shortfall when the battery would run
            # under the reserve before dawn; say why, or the two figures in one
            # sentence look like a mistake.
            _back = float(balance.drawn_before_dawn_kwh or 0.0)
            _more = (f", and about {_back:.0f} kWh more that the house will use "
                     f"before sunrise" if _back >= 0.5 else "")
            wants.append((self._household_import_target(snapshot, balance),
                          f"{_refill_word(balance)} "
                          f"({balance.import_kwh_grid:.0f} kWh short{_more})"))
        if soc < snapshot.dawn_target_pct:
            wants.append((min(snapshot.dawn_target_pct + 2.0, 98.0), "the reserve"))
        target  = max([level for level, _ in wants] or [0.0])
        # Name only what sets the level: "for the 20% minimum and tomorrow" when
        # tomorrow alone decides it would credit the minimum with a charge it is
        # not causing.
        because = [why for level, why in wants if level >= target - 0.5]
        target = min(target, 100.0)
        until  = _spoken_hm(tariff.charging_end)
        if target > soc + 0.5:
            buy_kwh = (target - soc) / 100.0 * snapshot.capacity_kwh
            reason = (f"Flux is not running the cheap window: charging about "
                      f"{buy_kwh:.0f} kWh to {target:.0f}% for {' and '.join(because)}, "
                      f"then holding until {until} with the house on the cheap grid")
        else:
            reason = (f"Flux is not running the cheap window: holding the battery at "
                      f"{soc:.0f}% until {until} with the house on the cheap grid")
        reason += _forecast_note(balance)
        return Decision(
            action          = ACTION_START_IMPORT,
            reason          = reason,
            power_watts     = 10000,
            target_soc_pct  = round(target, 1),
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
            import_kwh      = balance.import_kwh_grid,
            import_purpose  = CHEAP_WINDOW_PURPOSE,
        )

    @staticmethod
    def _check_event_cover(snapshot: ManagerSnapshot,
                           balance: SufficiencyBalance) -> Optional[Decision]:
        """Buy what an announced Axle event needs, when it is time (3.14).

        The sums are flux_strategy.event_cover's, done by the plugin with the
        half-hourly walk; this only acts on them. Nothing is bought once the
        battery is at the target, so a finished top-up cannot restart itself.
        """
        if not snapshot.event_cover_active:
            return None
        target = float(snapshot.event_cover_target_pct)
        if snapshot.charge_stalled_pct is not None:         # it takes no more than this
            target = min(target, float(snapshot.charge_stalled_pct))
            if (float(snapshot.event_cover_target_pct) > target
                    and (target - snapshot.current_soc_pct) / 100.0 * snapshot.capacity_kwh
                    < AGILE_TOP_UP_KWH):
                return None
        if target <= snapshot.current_soc_pct:
            return None
        return Decision(
            action          = ACTION_START_IMPORT,
            reason          = (f"Covering an Axle event: {snapshot.event_cover_reason}, "
                               f"charging to {target:.0f}%"),
            power_watts     = 10000,
            target_soc_pct  = target,
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
        )

    def _plan_tou_import(
        self,
        snapshot:   ManagerSnapshot,
        balance:    SufficiencyBalance,
        target_soc: float,
    ) -> Decision:
        """Plan tomorrow's import on Go/Flux/iGo/iFlux: buy it in the cheap window.

        v3.12. The old rule was "if the battery cannot last until the cheap window,
        buy tomorrow's whole shortfall NOW at the day rate". A battery that runs out
        before the cheap window does not black the house out — the house draws from
        the grid at the day rate, which is the same price as buying now, minus the
        round-trip loss. So tomorrow's shortfall always waits for the cheap window.
        3.14: the day-rate top-up for the Flux peak (3.12) is gone too — the day
        buys nothing but free hours and Axle cover (see evaluate).
        Live 26-Sep-2026: a dull day ran the old rule four times before midday,
        ratcheting the target from 34% to 54% at 24.4p with 2am 14.6p twelve hours
        away.
        """
        tariff      = snapshot.tariff
        now         = snapshot.now
        cheap_start = tariff.cheap_start
        cheap_end   = tariff.charging_end
        short_kwh   = balance.import_kwh_grid

        if not cheap_start or not cheap_end:
            # 3.14: HOLD, never "buy it now". The window goes missing when one
            # Octopus slot fetch fails, and buying at once then meant 10 kW at the
            # day or peak rate at any hour.
            return self._hold_import(
                balance, "the cheap window times are not known")

        # Are we currently in the cheap window? cheap_start/cheap_end are LOCAL
        # (Europe/London) HH:MM but snapshot.now is UTC — convert before comparing
        # or the test is an hour off in BST (mirrors the _plan_tracker_import path).
        now_hm = self._to_local(now).strftime("%H:%M")
        if self._time_in_window(now_hm, cheap_start, cheap_end):
            if snapshot.flux_owns_cheap_window:
                return self._leave_cheap_window_to_flux(balance, cheap_start, cheap_end,
                                                        now_open=True)
            # Go, Intelligent Go and Intelligent Flux. Holding the battery at full to the
            # end of the window was the other cure, but Intelligent Flux's is 21 hours long.
            closes = self._next_window_start(now, cheap_end)
            if (tariff.tariff_key != TARIFF_FLUX
                    and self._top_up_waits(
                        snapshot, target_soc, now,
                        last_chance=(closes is not None
                                     and closes - now <= LAST_TOP_UP_TIME))):
                return Decision(
                    action          = ACTION_SELF_CONSUMPTION,
                    reason          = (
                        f"{_refill_word(balance, capital=True)} is short by about "
                        f"{short_kwh:.0f} kWh, and {self._full_words(snapshot)}, or for "
                        f"{LAST_TOP_UP_KWH:.1f} kWh in the last half hour before "
                        f"{_spoken_hm(cheap_end)}"),
                    dawn_viable     = True,
                    soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
                )
            return Decision(
                action         = ACTION_START_IMPORT,
                reason         = (
                    f"{_refill_word(balance, capital=True)} is short by about "
                    f"{short_kwh:.0f} kWh, buying it now in "
                    f"the cheap window ({_spoken_hm(cheap_start)} to "
                    f"{_spoken_hm(cheap_end)})"
                ),
                power_watts    = 10000,
                target_soc_pct = target_soc,
            )

        next_window_dt = self._next_window_start(now, cheap_start)
        # Judged against the dawn that ENDS THE NIGHT the window belongs to, not
        # `dawn_dt` (the next dawn from now). After the cheap window closes at 05:00,
        # `dawn_dt` is still this morning's sunrise, and tomorrow's 02:00 window is
        # always "after" it, so the import was held every morning. 18-Oct-2026.
        window_day = (self._to_local(next_window_dt).strftime("%Y-%m-%d")
                      if next_window_dt is not None else None)
        if next_window_dt is None or self._window_is_after_its_own_dawn(
                next_window_dt, snapshot.dawn_times, window_day):
            # Not reachable with any Go/Flux window today; kept for a malformed one.
            # 3.14: held rather than bought at once, for the same reason as above.
            return self._hold_import(
                balance, "the cheap window opens after sunrise, which no real tariff "
                         "does")

        if snapshot.flux_owns_cheap_window:
            return self._leave_cheap_window_to_flux(balance, cheap_start, cheap_end,
                                                    now_open=False)

        # Does the battery last until the cheap window? Only the wording depends on
        # it now: either way the right move is to wait.
        cap_kwh   = snapshot.capacity_kwh
        floor_pct = max(snapshot.health_cutoff_pct, snapshot.reserve_floor_pct)
        floor_kwh = floor_pct / 100.0 * cap_kwh
        drain     = self._estimate_consumption_until(
            now, next_window_dt, snapshot.consumption_profile,
            snapshot.day_profiles)
        lasts     = (snapshot.current_soc_pct / 100.0 * cap_kwh) - drain >= floor_kwh
        window_words = _spoken_hm(cheap_start)
        reason = (f"{_refill_word(balance, capital=True)} is short by about "
                  f"{short_kwh:.0f} kWh, buying it in the "
                  f"cheap window from {window_words}")
        if not lasts:
            reason += (". The battery will run low before then and the house will "
                       "use the grid at the normal rate for a while, which costs the "
                       "same as buying it now without the charging loss")
        return Decision(
            action         = ACTION_SCHEDULE_IMPORT,
            reason         = reason,
            power_watts    = 10000,
            target_soc_pct = target_soc,
            scheduled_time = next_window_dt,
        )

    @staticmethod
    def _leave_cheap_window_to_flux(balance: SufficiencyBalance, cheap_start: str,
                                    cheap_end: str, now_open: bool) -> Decision:
        """Tomorrow is short, and the Flux controller buys it (v3.13).

        Until 5.115.0 the manager scheduled its own cheap-window import as well, and
        when it fired it pre-empted Flux and charged to its own, usually smaller,
        target: live 26-Sep-2026 02:01, Flux planned a charge to 34% with resale and
        was pushed aside for a manager charge to 33%, then 37.5%. Flux sizes the
        charge for the house, its commitments and the peak in one walk, so the
        window is its job. SELF_CONSUMPTION also retracts any schedule the manager
        queued before this took effect.
        """
        when = (f"now, in the cheap window ({_spoken_hm(cheap_start)} to "
                f"{_spoken_hm(cheap_end)})" if now_open
                else f"in the cheap window from {_spoken_hm(cheap_start)}")
        return Decision(
            action = ACTION_SELF_CONSUMPTION,
            reason = (f"{_refill_word(balance, capital=True)} is short by about "
                      f"{balance.import_kwh_grid:.0f} kWh. "
                      f"The Flux controller buys it {when}"),
        )

    def _plan_tracker_import(
        self,
        snapshot:   ManagerSnapshot,
        balance:    SufficiencyBalance,
        target_soc: float,
    ) -> Decision:
        """Plan import on Tracker tariff (flat rate, same price all day).

        On a flat-rate tariff, pre-charging the battery wastes ~6% in AC/DC/AC
        conversion with zero rate benefit. When battery is low, the inverter's
        Self Consumption mode imports from the grid directly to the house with
        no conversion loss. Battery passthrough is more efficient in this case.

        Only exception: if tomorrow's Tracker rate is published and 10%+ cheaper,
        defer a small import to 00:05. The rate saving (~3p+/kWh typical) exceeds
        the ~1.4p round-trip efficiency loss, so it's worth pre-charging then.
        """
        tariff        = snapshot.tariff
        now           = snapshot.now
        today_rate    = tariff.today_rate_p
        tomorrow_rate = tariff.tomorrow_rate_p
        cap_kwh       = snapshot.capacity_kwh
        floor_kwh     = snapshot.health_cutoff_pct / 100.0 * cap_kwh

        # Defer to 00:05 if tomorrow's rate is meaningfully cheaper
        if (tomorrow_rate is not None
                and today_rate is not None
                and today_rate > 0
                and tomorrow_rate < today_rate * TRACKER_DEFER_THRESHOLD):

            # Build midnight at Europe/London (00:00 local), not at now.tzinfo.
            # `now` is UTC, so a naive .replace(tzinfo=now.tzinfo) places the
            # boundary at UTC midnight — which is 01:00 BST in summer. The
            # cheap-rate Tracker boundary is local-time midnight.
            # WAS pytz-only with a silent UTC fallback (fixed v5.55.3). Without
            # pytz it built midnight in UTC — 01:00 BST — and the overnight drain
            # was measured to the wrong instant, with nothing logged.
            local_now      = _to_london(now)
            midnight_naive = datetime.combine(
                local_now.date() + timedelta(days=1), datetime.min.time()
            )
            midnight_dt = _london_localise(midnight_naive)
            midnight_dt = (
                midnight_dt.astimezone(now.tzinfo or timezone.utc)
                if midnight_dt is not None
                else midnight_naive.replace(tzinfo=now.tzinfo or timezone.utc)
            )

            drain_to_midnight   = self._estimate_consumption_until(
                now, midnight_dt, snapshot.consumption_profile,
                snapshot.day_profiles
            )
            soc_at_midnight_kwh = (snapshot.current_soc_pct / 100.0 * cap_kwh) - drain_to_midnight

            if soc_at_midnight_kwh >= floor_kwh:
                saving_p    = round(today_rate - tomorrow_rate, 2)
                import_time = midnight_dt + timedelta(minutes=5)
                return Decision(
                    action         = ACTION_SCHEDULE_IMPORT,
                    reason         = (
                        f"{_refill_word(balance, capital=True)} at risk - Tracker rate "
                        f"tomorrow {tomorrow_rate:.2f}p "
                        f"({saving_p:.2f}p/kWh cheaper than today {today_rate:.2f}p, "
                        f"exceeds ~1.4p/kWh efficiency loss). Deferring import to 00:05"
                    ),
                    power_watts    = 10000,
                    target_soc_pct = target_soc,
                    scheduled_time = import_time,
                )

        # Same rate all day — let inverter import direct to house as needed.
        # Pre-charging wastes ~6% (AC→DC→AC) at no rate benefit.
        rate_str = f"{today_rate:.2f}p/kWh" if today_rate else "unknown rate"
        return Decision(
            action          = ACTION_SELF_CONSUMPTION,
            reason          = (
                f"{_refill_word(balance, capital=True)} shortfall "
                f"({balance.available_tomorrow_kwh:.1f} kWh avail, "
                f"need {balance.tomorrow_need_kwh:.1f}) - Tracker flat rate ({rate_str}). "
                f"Grid imports direct to house; pre-charging wastes ~6% conversion loss "
                f"with no rate benefit"
            ),
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
        )

    def _hold_import(self, balance: SufficiencyBalance, why: str,
                     purpose: str = "tomorrow", reserve_pct: float = 0.0) -> Decision:
        """A grid import is wanted and the plugin has no price to buy it at.

        v5.100.0. Passthrough, not a blind 10 kW import: the house draws what it
        needs from the grid as it needs it, which is the baseline the round-trip gate
        already prefers on flat days and cannot cost more than an unknown price would.
        import_held=True is the executor's cue to say so (a WARNING and one Pushover a
        day) — a hold that reads like "24h sufficient" is the fault, not the hold.
        purpose "reserve" (v5.101.0) is the power-cut floor rather than tomorrow's
        deficit; the notice is worded from it.
        """
        if purpose == "reserve":
            reason = (f"Reserve short ({balance.import_kwh:.1f} kWh to hold {reserve_pct:.0f}% "
                      f"at dawn) - top-up HELD: {why}. The battery keeps what it has "
                      f"until a price is available")
        else:
            reason = (f"{_refill_word(balance, capital=True)} shortfall "
                      f"({balance.available_tomorrow_kwh:.1f} kWh avail, "
                      f"need {balance.tomorrow_need_kwh:.1f}) - import HELD: {why}. "
                      f"Grid supplies the house directly until a price is available")
        return Decision(
            action          = ACTION_SELF_CONSUMPTION,
            reason          = reason,
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
            import_kwh      = round(float(balance.import_kwh_grid), 2),
            import_held     = True,
            import_held_why = why,
            import_held_today = balance.rest_of_today and purpose != "reserve",
            import_purpose  = purpose,
        )

    def _plan_agile_import(
        self,
        snapshot:   ManagerSnapshot,
        balance:    SufficiencyBalance,
        target_soc: float,
        purpose:    str = "tomorrow",
    ) -> Decision:
        """Plan import on Agile — start where the whole CHARGE is cheapest.

        v5.100.0 (10-09-2026 review, docs/agile-readiness-review-brief.md). Until
        then this picked the single cheapest half-hour before dawn and the executor
        charged forward from it to target. On Agile the cheapest half-hour is often
        a spike-down at the tail of the trough or on the morning ramp, so the block
        it starts climbs. Replayed over 150 real region-F nights (Oct-2025 to
        Feb-2026, product AGILE-24-10-01, 20 kWh at 9.5 kW, measured 10-09-2026):
        single-slot start GBP 421.16, cheapest contiguous block GBP 396.38 —
        GBP 24.79 a season, GBP 61.63 at 30 kWh a night, GBP 44.06 if the battery
        only takes 6 kW. The N cheapest non-contiguous half-hours would save a
        further GBP 6.01 but need an executor that stops and restarts; not built.

        The block is n half-hours from a candidate start, n from the GRID-side need
        at the inverter's charge rate (the executor charges at inverterMaxKw). Every
        half-hour of the block must be priced — a block that runs past the published
        slots is not a candidate, so the planner never buys an unpriced half-hour.
        The slot in progress IS a candidate: importing now is sometimes the best
        move (a midday plunge before tomorrow's rates publish) and `now < dt` used to
        exclude it. The round-trip gate judges the block's MEAN, not its cheapest
        half-hour, against the daytime reference.

        Three things this deliberately no longer does, each of them a 10 kW import
        with no price on it: import "now" when there are no slots, import "now" when
        no published slot lies before dawn, and import "now" when the battery cannot
        "safely reach" the cheap slot. The first two HOLD (see _hold_import). The
        third is dropped outright: a battery that meets its discharge floor before
        the cheap block leaves the house on grid for its own load (~0.3 kWh/h at the
        evening rate) instead of buying the whole deficit at that rate — on the
        29-Nov-2025 shape that is 19 kWh at 32.5p against ~2 kWh at 17p.

        A plan for the rest of today (balance.rest_of_today, 3.21) may begin at any time
        before the evening peak: on a dull day "dawn" is noon, and the hours just after
        it are often the cheapest left. It is judged against the hours that it would
        spare the house (_agile_spared_rate), not the whole afternoon and evening.

        purpose (v5.101.0): "tomorrow" buys the deficit and is gated on the
        round-trip comparison; "reserve" buys the power-cut floor through the same
        block selection and is not gated — see _plan_agile_reserve.
        """
        tariff  = snapshot.tariff
        now     = snapshot.now
        dawn_dt = balance.dawn_dt

        if not tariff.agile_slots or dawn_dt is None:
            return self._hold_import(balance, "no Agile rates to plan from",
                                     purpose, snapshot.dawn_target_pct)

        # Block shape: n half-hours of grid-side energy at the charge rate.
        charge_kw = max(1.0, float(snapshot.inverter_max_kw or 10.0))
        per_slot  = charge_kw * 0.5
        need_grid = max(float(balance.import_kwh_grid), MIN_IMPORT_KWH)
        n_slots   = max(1, int(-(-need_grid // per_slot)))
        energies  = [per_slot] * (n_slots - 1) + [need_grid - per_slot * (n_slots - 1)]

        if balance.rest_of_today and purpose != "reserve":
            local_now  = _to_london(now)
            begin_by   = self._local_hour(local_now.date(), AGILE_PEAK_HOUR, now, local_now)
            begin_word = self._clock_label(begin_by)
        else:
            begin_by, begin_word = dawn_dt, "dawn"

        half  = timedelta(minutes=30)
        slots = sorted(tariff.agile_slots, key=lambda s: s[0])
        by_dt = {dt: rate for dt, rate in slots}
        best  = None                    # (cost, start_dt, block rates)
        for start_dt, _ in slots:
            if start_dt + half <= now or start_dt >= begin_by:
                continue                # already over, or too late to be of use
            block = []
            if balance.rest_of_today:
                # Half an hour with two minutes left buys two minutes' worth: priced as
                # a whole one, a charge at 3:58pm was all but wholly at the 4pm price.
                share    = min(1.0, (start_dt + half - now) / half)
                first    = min(need_grid, per_slot * share)
                n_slots  = 1 + max(0, math.ceil((need_grid - first) / per_slot - 1e-9))
                energies = [first] + [per_slot] * (n_slots - 2)
                energies += [need_grid - sum(energies)] if n_slots > 1 else []
            for k in range(n_slots):
                rate = by_dt.get(start_dt + k * half)
                if rate is None:
                    block = None
                    break               # runs into a half-hour nobody has priced
                block.append(rate)
            if block is None:
                continue
            cost = sum(r * e for r, e in zip(block, energies))
            if best is None or cost < best[0]:
                best = (cost, start_dt, block)

        if best is None:
            return self._hold_import(
                balance, f"the published Agile slots do not cover a charge before {begin_word}",
                purpose, snapshot.dawn_target_pct)

        cost, start_dt, block = best
        # Prices are quoted to 4 dp; rounding the mean the same way keeps a flat
        # block exact at the break-even boundary instead of a float hair under it.
        mean_p    = round(cost / need_grid, 4)
        effective = mean_p / max(0.01, snapshot.efficiency)
        against   = "daytime average"
        reference = None
        if balance.rest_of_today:
            against   = "for the hours it would spare"
            reference = self._agile_spared_rate(snapshot, balance.import_kwh)
        if reference is None:
            against   = "daytime average"
            reference = self._agile_daytime_reference_rate(tariff, dawn_dt)
        end_dt    = start_dt + len(block) * half
        span      = (f"{self._to_local(start_dt).strftime('%H:%M')}-"
                     f"{self._to_local(end_dt).strftime('%H:%M')}")

        # 3.21: until 4pm tomorrow's night has no prices, and a dull day bought the whole
        # of tomorrow at this afternoon's. It waits, unless this is as cheap as the night
        # just gone. (The rest of today has been seen to first: see rest_of_today.)
        night_p = self._agile_last_night_low(tariff, now)
        local_start = self._to_local(start_dt)
        if (purpose == "tomorrow" and not balance.rest_of_today and night_p is not None
                and AGILE_MORNING_HOUR <= _to_london(now).hour < AGILE_PEAK_HOUR
                and local_start.date() == _to_london(now).date()
                and local_start.hour < AGILE_PEAK_HOUR and mean_p > night_p):
            return Decision(
                action          = ACTION_SELF_CONSUMPTION,
                reason          = (
                    f"{_refill_word(balance, capital=True)} is short by "
                    f"{balance.import_kwh:.1f} kWh - waiting for tomorrow's prices, due "
                    f"about 4pm: {span} averages {mean_p:.2f}p and last night went as low "
                    f"as {night_p:.2f}p"),
                dawn_viable     = True,
                soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
                import_waits    = True,
            )

        # Round-trip break-even (v5.44.0): pre-charging loses ~6% in AC->DC->AC
        # conversion, so the block only beats letting the inverter pass grid
        # straight to the house tomorrow when mean / efficiency undercuts
        # tomorrow's daytime rates.
        if purpose == "tomorrow" and reference is not None and effective >= reference:
            return Decision(
                action          = ACTION_SELF_CONSUMPTION,
                reason          = (
                    f"{_refill_word(balance, capital=True)} shortfall - cheapest Agile "
                    f"block {span} averages "
                    f"{mean_p:.2f}p, {effective:.2f}p after "
                    f"~{(1 - snapshot.efficiency) * 100:.0f}% conversion loss, vs "
                    f"{reference:.2f}p {against}. Grid imports direct to house "
                    f"instead; pre-charging would cost more than it saves"
                ),
                dawn_viable     = True,
                soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
            )
        # Full, or nearly: see _top_up_waits. A battery under its power-cut reserve is never
        # kept waiting, unless it has shown that it takes no more.
        if ((purpose == "tomorrow" or snapshot.current_soc_pct >= snapshot.dawn_target_pct
                or snapshot.charge_stalled_pct is not None)
                and target_soc >= self._full_pct(snapshot)):
            if self._top_up_waits(snapshot, target_soc, start_dt):
                return Decision(
                    action          = ACTION_SELF_CONSUMPTION,
                    reason          = (
                        f"{_refill_word(balance, capital=True)} is short by "
                        f"{balance.import_kwh:.1f} kWh, and {self._full_words(snapshot)}"),
                    dawn_viable     = True,
                    soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
                )
            if start_dt <= now and self._top_up_runs_into_dearer(
                    by_dt, start_dt, now, self._room_at(snapshot, target_soc, now), charge_kw):
                return Decision(
                    action          = ACTION_SELF_CONSUMPTION,
                    reason          = (
                        f"{_refill_word(balance, capital=True)} is short by "
                        f"{balance.import_kwh:.1f} kWh, but the battery is at "
                        f"{snapshot.current_soc_pct:.0f}% and the price goes up at "
                        f"{self._to_local(start_dt + half).strftime('%H:%M')}, before a "
                        f"top-up could finish. It waits for a better half hour"),
                    dawn_viable     = True,
                    soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
                )
        if purpose == "reserve":
            head = "Reserve short"
            tail = f" to hold {snapshot.dawn_target_pct:.0f}% at dawn"
        else:
            head, tail = f"{_refill_word(balance, capital=True)} at risk", ""
        if start_dt <= now + timedelta(minutes=5):
            return Decision(
                action         = ACTION_START_IMPORT,
                reason         = (
                    f"{head} - cheapest Agile block {span} is now "
                    f"({mean_p:.2f}p/kWh average), importing {need_grid:.1f} kWh{tail}"
                ),
                power_watts    = 10000,
                target_soc_pct = target_soc,
                import_kwh     = round(need_grid, 2),
                import_purpose = purpose,
            )
        return Decision(
            action         = ACTION_SCHEDULE_IMPORT,
            reason         = (
                f"{head} - Agile import {span} ({mean_p:.2f}p/kWh average, "
                f"{min(block):.2f}p cheapest half-hour){tail}"
            ),
            power_watts    = 10000,
            target_soc_pct = target_soc,
            scheduled_time = start_dt,
            import_kwh     = round(need_grid, 2),
            import_purpose = purpose,
        )

    @staticmethod
    def _top_up_runs_into_dearer(by_dt, slot_dt: datetime, now: datetime, room_kwh: float,
                                 charge_kw: float) -> bool:
        """True when a top-up begun now would run on into a dearer half hour.

        3.23. The planner prices the whole shortfall, and a full battery takes only what it
        has room for, so a 2 kWh top-up could begin at 6:27am at the 6am price and be bought
        at the 6:30 one. Only for what fits in half an hour: a bigger charge is a real one,
        and its block has been priced. On real prices, 1 October to 22 December 2026, it is
        cheaper than beginning at once; beginning early, to be done in time, was dearer.
        Not in the last half hour before the peak: that charge is stopped at 4pm, and what
        it buys is wanted straight away.
        """
        half = timedelta(minutes=30)
        end  = _to_london(slot_dt + half)
        if (end.hour, end.minute) == (AGILE_PEAK_HOUR, 0):
            return False
        after = by_dt.get(slot_dt + half)
        if after is None or after <= by_dt[slot_dt] or room_kwh > charge_kw * 0.5:
            return False
        return room_kwh / charge_kw > (slot_dt + half - now) / timedelta(hours=1)

    def _room_at(self, snapshot: ManagerSnapshot, target_soc: float, when: datetime) -> float:
        """kWh the battery could take at that time, before it reaches target_soc."""
        room = (target_soc - snapshot.current_soc_pct) / 100.0 * snapshot.capacity_kwh
        if when > snapshot.now:
            room += self._estimate_consumption_until(
                snapshot.now, when, snapshot.consumption_profile, snapshot.day_profiles)
        return max(0.0, room)

    @staticmethod
    def _agile_last_night_low(tariff: TariffData, now: datetime) -> Optional[float]:
        """The cheapest half-hour from midnight to 6am today, or None if none is held."""
        today = _to_london(now).date()
        night = [rate for dt, rate in tariff.agile_slots
                 if _to_london(dt).date() == today and _to_london(dt).hour < AGILE_MORNING_HOUR]
        return min(night) if night else None

    def _agile_spared_rate(self, snapshot: ManagerSnapshot,
                           short_kwh: float) -> Optional[float]:
        """Mean price of the half-hours a charge for the rest of today would spare.

        The house runs on the battery first, so a day that is short is short at its
        end: the hours are found by going back from midnight until the house's use
        comes to the shortfall. A small shortfall falls in the late evening, which is
        cheap, and a large one reaches back into the peak. None when nothing today has
        a price, or the house's use by the half-hour is not known.
        """
        local_now = _to_london(snapshot.now)
        use       = self._use_left_today(
            need_for_weekday(snapshot, local_now.weekday()),
            profile_for_weekday(snapshot, local_now.weekday()) or [], local_now)
        prices = {}
        for dt, rate in snapshot.tariff.agile_slots:
            local = self._to_local(dt)
            if local.date() == local_now.date():
                prices[local.hour * 2 + local.minute // 30] = rate
        if not use or not prices or short_kwh <= 0.0:
            return None
        cost = met = 0.0
        for slot in sorted(use, reverse=True):
            # 11pm to midnight is not published until the afternoon: the nearest is.
            near  = min(prices, key=lambda have: (abs(have - slot), have))
            part  = min(use[slot], short_kwh - met)
            cost += part * prices[near]
            met  += part
            if met >= short_kwh - 1e-9:
                break
        return cost / met if met > 0.0 else None

    @staticmethod
    def _agile_daytime_reference_rate(tariff: TariffData, dawn_dt):
        """Mean of tomorrow's daytime Agile slots (dawn -> dawn+12h), the
        passthrough price an overnight pre-charge competes against.

        Tomorrow is unpublished until ~16:00, and until v5.100.0 the fallback was
        today_rate_p — on Agile the CURRENT half-hour, which at 17:00 is the peak
        (flatters any import) and in a midday plunge is negative (refuses every
        import). Replayed over 150 winter days (10-09-2026) it flipped the verdict
        in 297 of 2,284 daytime half-hours; today's own daytime mean, the same
        12-hour window one day earlier, flipped none. So that is the fallback now.
        today_rate_p is reached only when neither day has a daytime slot, and None
        when there is no reference at all (the caller then imports ungated, as it
        has since v5.44.0).
        """
        if tariff.agile_slots and dawn_dt is not None:
            for days_back in (0, 1):
                start = dawn_dt - timedelta(days=days_back)
                day_rates = [r for dt, r in tariff.agile_slots
                             if start <= dt < start + timedelta(hours=12)]
                if day_rates:
                    return sum(day_rates) / len(day_rates)
        return tariff.today_rate_p or None

    def _plan_flexible_import(
        self,
        snapshot:   ManagerSnapshot,
        balance:    SufficiencyBalance,
        target_soc: float,
    ) -> Decision:
        """Plan import on Flexible Octopus (flat rate, no time-of-use windows).

        Same logic as Tracker: pre-charging a flat-rate battery wastes ~6% in
        conversion losses with no rate benefit. Inverter imports direct to house
        automatically when battery is low — more efficient, same price.
        """
        tariff   = snapshot.tariff
        rate_str = f"{tariff.today_rate_p:.2f}p/kWh" if tariff.today_rate_p else "flat rate"
        return Decision(
            action          = ACTION_SELF_CONSUMPTION,
            reason          = (
                f"{_refill_word(balance, capital=True)} shortfall "
                f"({balance.available_tomorrow_kwh:.1f} kWh avail, "
                f"need {balance.tomorrow_need_kwh:.1f}) - Flexible flat rate ({rate_str}). "
                f"Grid imports direct to house; pre-charging wastes ~6% conversion loss "
                f"with no rate benefit"
            ),
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
        )

    # ================================================================
    # Solar Overflow (Daytime Export)
    # ================================================================

    @staticmethod
    def _overflow_dwell_blocked(snapshot: ManagerSnapshot) -> bool:
        """True while the post-release quiet period is still running (v3.10).

        Bounds how often the overflow cap can be re-applied, whatever the surplus
        does. Only ever blocks an ENGAGE — the release path never consults it.

        Fails OPEN on anything unexpected. A missing or unusable stamp means the
        plugin has not released this run (the normal case at startup), and an
        unusable one must not be able to lock the export out for the day: the
        threshold is the primary defence and this is only the backstop. Handles a
        naive stamp too, since a datetime that lost its tzinfo would otherwise
        raise on the subtraction and take the whole decision down with it.
        """
        released_at = snapshot.solar_overflow_released_at
        if released_at is None:
            return False
        try:
            if released_at.tzinfo is None:
                released_at = released_at.replace(tzinfo=timezone.utc)
            elapsed_min = (snapshot.now - released_at).total_seconds() / 60.0
        except (TypeError, AttributeError, ValueError, OverflowError):
            return False
        # Negative elapsed = a stamp in the future (clock step). Treat as not blocked
        # rather than as an unbounded block.
        return 0.0 <= elapsed_min < SOLAR_OVERFLOW_MIN_DWELL_MIN

    @staticmethod
    def _overflow_bank_first_blocked(snapshot: ManagerSnapshot) -> bool:
        """True while daytime export must wait for the battery to reach the gate SOC.

        ONE-SIDED BY CONSTRUCTION: the caller consults this only on the ENGAGE path,
        so it can delay a start and can never stand a running export down. That is
        what keeps the v3.10 stability argument intact — the set of ticks that engage
        is a strict subset of today's, so the transition count cannot rise.

        Fails OPEN on anything unexpected, exactly like the dwell above: a gate that
        cannot read its inputs must fall back to today's behaviour, never lock export
        out for the day.
        """
        max_kwh = float(snapshot.solar_overflow_bank_first_max_kwh or 0.0)
        if max_kwh <= 0.0:
            return False                      # feature off — a provable no-op

        # A storm owns the target (100%) and _apply_storm_override already suppresses
        # export below the storm release SOC. Exempting makes "no storm regression"
        # provable rather than argued, and costs nothing: during a storm both policies
        # want the same thing, which is a full battery.
        if snapshot.storm_active:
            return False

        max_kwh = min(max_kwh, SOLAR_OVERFLOW_BANK_FIRST_KWH_MAX)
        try:
            raw_today = float(snapshot.raw_today_kwh)
        except (TypeError, ValueError):
            return False                      # unreadable forecast -> today's behaviour

        # A missing or zero forecast is UNKNOWN, never small. Without this the
        # comparison reads 0.0 < 40.0 as "small day" and holds export off on the
        # strength of a reading that never arrived — the fail-OPEN promise in the
        # docstring above, which the arithmetic quietly broke.
        if raw_today <= 0.0 and not snapshot.bank_first_small_latched:
            return False

        # bank_first_small_latched tracks the freshest COMPLETE forecast FOR TODAY
        # (plugin.py's _record_bank_first_metrics keeps it in step, both directions,
        # as of 05-Sep-2026 — it used to arm SMALL once and never clear, which is
        # exactly the shape of bug this file's own header now warns against). The
        # live raw_today check alongside it is the same-tick fallback for whenever
        # that stored value has not caught up yet within this cycle.
        small_day = bool(snapshot.bank_first_small_latched) or (raw_today < max_kwh)
        if not small_day:
            return False                      # big day — today's pacing earns its keep

        soc_gate = min(SOLAR_OVERFLOW_BANK_FIRST_SOC_MAX,
                       max(0.0, float(snapshot.solar_overflow_bank_first_soc)))
        try:
            return float(snapshot.current_soc_pct) < soc_gate
        except (TypeError, ValueError):
            return False

    def _overflow_skip_reason(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> Tuple[str, str]:
        """(tag, audit message) naming whichever gate actually refused.

        Walks the gates in the SAME order as _check_solar_overflow. One gate order,
        two readers — the discipline _overflow_physics_surplus was consolidated to in
        v3.9, after two copies of one subtraction had silently drifted apart.

        Fixes a mislabel that is live today: the old block quoted a physics surplus
        whatever had refused, so a day turned down by the 24-hour surplus gate read as
        though the physics gate had judged it. From October the forecast is below the
        bank-first threshold on nearly every day, so a wrong attribution here would be
        the line the owner reads every single day of the season this exists for.
        """
        if not balance.is_daytime:
            return ("night", "skipped - night (daytime gate)")

        if balance.surplus_kwh < MIN_EXPORT_KWH:
            return ("surplus_24h",
                    f"skipped - 24h surplus {balance.surplus_kwh:.1f} kWh below the "
                    f"{MIN_EXPORT_KWH:.1f} kWh minimum: every kWh is worth more kept")

        _surplus   = self._overflow_physics_surplus(snapshot, balance)
        _threshold = (SOLAR_OVERFLOW_RELEASE_KWH if snapshot.solar_overflow_active
                      else SOLAR_OVERFLOW_ENGAGE_KWH)
        if _surplus < _threshold:
            return ("physics",
                    f"skipped - physics surplus {_surplus:+.1f} kWh vs "
                    f"{_threshold:.1f} kWh "
                    f"{'release' if snapshot.solar_overflow_active else 'engage'} "
                    f"threshold, 24h surplus {balance.surplus_kwh:.1f} kWh")

        # Everything below here is engage-only — a running export is never stood down
        # by these, so reaching them at all means solar_overflow_active is False.
        if self._overflow_dwell_blocked(snapshot):
            return ("dwell",
                    f"skipped - re-engage dwell running "
                    f"({SOLAR_OVERFLOW_MIN_DWELL_MIN:.0f} min since the last release)")

        if self._overflow_bank_first_blocked(snapshot):
            soc_gate = min(SOLAR_OVERFLOW_BANK_FIRST_SOC_MAX,
                           max(0.0, float(snapshot.solar_overflow_bank_first_soc)))
            return ("bank_first",
                    f"skipped - banking first: SOC {snapshot.current_soc_pct:.1f}% below "
                    f"{soc_gate:.0f}%, and today's {snapshot.raw_today_kwh:.1f} kWh forecast "
                    f"cannot fill the {snapshot.max_export_kw:.0f} kW export cap. Physics "
                    f"surplus {_surplus:+.1f} kWh would otherwise have started an export")

        # Should be unreachable — _check_solar_overflow returned None with every known
        # gate passing. Say so rather than inventing a reason.
        return ("unknown",
                f"skipped - no gate claimed the refusal (physics surplus {_surplus:+.1f} kWh, "
                f"24h surplus {balance.surplus_kwh:.1f} kWh). This is a bug - please report it")

    def _overflow_physics_surplus(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> float:
        """kWh of solar today that cannot fit in the battery: the physics gate's number.

        > 0 means the day will genuinely overflow and the surplus should be exported
        rather than clipped. The ONE definition — both the gate and the audit line read
        it from here, so the log can never quote a different figure from the one the
        decision was made on. (v3.9 consolidated five copies of a timezone conversion
        for exactly this reason; two of them had silently drifted.)

        Note the headroom term is to 100%, not to the pacing target: the question is
        whether the energy physically fits, which the target does not change.

        v5.135.0: room kept for a booked free hour later today counts as already
        taken. The grid fills it for nothing, so the sun cannot use it either.
        """
        headroom_kwh   = (100.0 - snapshot.current_soc_pct) / 100.0 * snapshot.capacity_kwh
        net_to_battery = balance.remaining_solar_kwh - balance.remaining_home_to_dusk_kwh
        hh_room_kwh, _ = self._overflow_happy_hour_room(snapshot, balance)
        return net_to_battery - headroom_kwh + hh_room_kwh

    def _overflow_happy_hour_room(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> Tuple[float, float]:
        """(kWh, hours to its start) of battery room to keep for a booked free hour.

        v5.135.0. CliveS, 25-Oct-2026: Solar Overflow was pacing the battery to full
        by the 4pm peak with a free hour booked for 2pm, so the sun filled the room
        the grid would have filled for nothing, and the free hour found the battery
        nearly full. Every kWh of that room the sun takes is a kWh exported at 9.7p
        that the free hour would have replaced at 0p.

        The room is what the free hour can actually fill: from the floor the pacing
        may go down to (`solar_overflow_min_end_pct`, the power-cut level) up to the
        free hour's own target, and no more than the hour can bring in. Only a free
        hour that starts before dusk counts; one that is live is the import
        branch's business, not this one's. Any error keeps no room, which is the
        behaviour before this existed.
        """
        try:
            start = snapshot.happy_hour_next_start
            if start is None or snapshot.happy_hour_active:
                return 0.0, 0.0
            hours_to_start = (start - snapshot.now).total_seconds() / 3600.0
            if hours_to_start <= 0.0 or hours_to_start >= float(balance.hours_to_dusk):
                return 0.0, 0.0
            span_pct = (self._happy_hour_target_pct(snapshot)
                        - float(snapshot.solar_overflow_min_end_pct))
            room_kwh = min(max(0.0, float(snapshot.happy_hour_next_kwh)),
                           max(0.0, span_pct) / 100.0 * snapshot.capacity_kwh)
            return room_kwh, hours_to_start
        except Exception:                                    # noqa: BLE001
            return 0.0, 0.0

    def _overflow_pacing_hours(self, snapshot: ManagerSnapshot,
                               hours_to_dusk: float) -> Tuple[float, str]:
        """How long the overflow charge has to reach its target, and what the deadline is.

        Dusk, except on standard Octopus Flux before the 16:00 peak, where it is 16:00.
        CliveS, 17-Sep-2026. On Flux a kWh exported in the day earns the standard 9.7p
        while the same kWh held until 16:00 sells at 27.7p (about 21p after losses and
        wear) or saves 34p of peak import. Pacing to dusk let the battery reach the
        peak window lower than it needed to be, having sold the difference at 9.7p.
        The physics gate still decides WHETHER solar overflows (to dusk); only the
        rate changes, so a day that cannot fill the battery is untouched. Intelligent
        Flux has different windows and keeps dusk.
        """
        try:
            if snapshot.tariff.tariff_key != TARIFF_FLUX:
                return hours_to_dusk, "dusk"
            now_local  = self._to_local(snapshot.now)
            peak_local = now_local.replace(hour=FLUX_PEAK_START_HOUR, minute=0,
                                           second=0, microsecond=0)
            hours_to_peak = (peak_local - now_local).total_seconds() / 3600.0
            if hours_to_peak <= 0.0 or hours_to_peak >= hours_to_dusk:
                return hours_to_dusk, "dusk"
            return hours_to_peak, "the 4pm Flux peak"
        except Exception:                                    # noqa: BLE001
            return hours_to_dusk, "dusk"             # fail to the old behaviour

    def _flux_clip_risk_passed(self, snapshot: ManagerSnapshot) -> bool:
        """True on standard Flux once nothing left of today's sun can clip.

        CliveS, 17-Sep-2026: bank the extra solar to 100% rather than sell it at 9.7p,
        because a stored kWh saves buying one at 14.6p overnight (about 15.5p after
        losses). The July argument for 95% was clipping: once full, PV above the house
        plus the 4 kW export cap is thrown away. So 100% is aimed at only when every
        remaining hour's forecast PV, grossed up by FLUX_CLIP_GUST_FACTOR, fits under
        the house's expected use plus the export cap.

        Conservative everywhere it can be: no forecast for the rest of today, a
        missing consumption profile (house taken as zero), or any error all answer
        False, which keeps the ordinary 95% target.

        A MORNING BEHIND ITS FORECAST DOES NOT MAKE THE AFTERNOON SAFE (5.152.0).
        The tracking factor may raise the forecast here and never lower it. This
        house's mornings are shaded, so before noon the day runs behind a forecast
        that does not know it, and the factor reads low on days whose afternoon
        still goes over the line. On the forecast archive for September and
        October 2026, with the forecast's hours put right, a factor allowed to
        lower the forecast called the day safe at 10am on 10 of 30 days with an
        hour over 4.5 kW still to come; held at one or above, on 3 (the old,
        late hours: 2). Erring this way costs the last five points sold at the
        export rate where they could have been banked; erring the other way
        throws sun away. docs/solar-time-of-day.md has the figures.
        """
        try:
            if snapshot.tariff.tariff_key != TARIFF_FLUX:
                return False
            local_now = self._to_local(snapshot.now).replace(tzinfo=None)
            now_hour  = local_now.replace(minute=0, second=0, microsecond=0)
            today     = local_now.strftime("%Y-%m-%d")
            scale     = (float(snapshot.bias_factor_today or 1.0)
                         * max(1.0, float(snapshot.pv_tracking_factor or 1.0)))
            today_p   = profile_for_weekday(snapshot, local_now.weekday()) or []
            profile   = today_p if len(today_p) == 48 else None
            seen = False
            for key, wh in (snapshot.forecast_p50 or {}).items():
                if not str(key).startswith(today):
                    continue
                key_dt = datetime.strptime(key, "%Y-%m-%d %H:%M:%S")
                if key_dt < now_hour:
                    continue
                seen     = True
                pv_kw    = float(wh) / 1000.0 * scale      # Wh in an hour = mean kW
                house_kw = (float(profile[key_dt.hour * 2]) + float(profile[key_dt.hour * 2 + 1])
                            if profile else 0.0)
                if pv_kw * FLUX_CLIP_GUST_FACTOR > house_kw + float(snapshot.max_export_kw):
                    return False
            return seen
        except Exception:                                    # noqa: BLE001
            return False

    def _happy_hour_target_pct(self, snapshot: ManagerSnapshot) -> float:
        """How full a free Happy Hour may fill the battery. v5.112.0.

        The standing daily target (`solarOverflowTargetSoc`, 95) keeps room for
        sunshine that would otherwise clip. CliveS's Flux rule of 17-Sep-2026
        takes the battery to 100% once nothing left of today's sun can clip, and
        free grid power is a better reason to fill the last five points than
        9.7p sunshine is — so the same test decides it here. Another tariff, a
        forecast that is missing or doubtful, or any error keeps the target.

        v5.135.0: a storm takes it to 100% as well, as it does Solar Overflow's
        target. A storm is the one time a full battery is worth having, and free
        grid power is the cheapest way there.
        """
        base = float(snapshot.solar_overflow_target_pct)
        if snapshot.storm_active:
            return max(base, 100.0)
        if self._flux_clip_risk_passed(snapshot):
            return max(base, 100.0)
        return base

    def _check_solar_overflow(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> Optional[Decision]:
        """Daytime export: cap charge rate so PV surplus flows to grid.

        Three gates before exporting:
          0. Daytime gate: balance.is_daytime must be True (dawn to dusk)
          1. 24h surplus gate: balance.surplus_kwh >= MIN_EXPORT_KWH
             If we don't have 24h surplus, keep every kWh — it's worth more
             overnight (20p+) than exported at 12p.
          2. Physics gate: remaining_solar - remaining_home > battery_headroom
             Only cap charge if solar would genuinely overflow the battery today.
             (24h surplus can be positive just because the battery is high, even
             if solar today won't fill it — no clipping risk in that case.)
             v3.10: hysteresis. Starting needs a margin of SOLAR_OVERFLOW_ENGAGE_KWH
             plus SOLAR_OVERFLOW_MIN_DWELL_MIN since the last release; an export
             already running only stops below SOLAR_OVERFLOW_RELEASE_KWH. Stopping
             is never delayed.

        If all three pass:
          required_charge_kw = headroom / hours_to_dusk  (fills battery exactly at dusk)
          export_kw          = min(pv_surplus - required_charge, DNO cap)
          cap_w              = max(MIN, pv_surplus_w - export_w)

        Mode stays 0x02 throughout — only HOLD_ESS_MAX_CHARGE is written.
        """
        # ── 0. Daytime gate ───────────────────────────────────────────────
        if not balance.is_daytime:
            return None

        # ── 1. 24h surplus gate ───────────────────────────────────────────
        if balance.surplus_kwh < MIN_EXPORT_KWH:
            return None

        # ── 2. Physics gate: will solar actually overflow the battery? ────
        remaining_solar_kwh = balance.remaining_solar_kwh
        remaining_home_kwh  = balance.remaining_home_to_dusk_kwh
        hours_to_dusk       = balance.hours_to_dusk
        solar_surplus       = self._overflow_physics_surplus(snapshot, balance)

        # v3.10: asymmetric thresholds. Already capping -> hold until the surplus goes
        # properly negative (unchanged from pre-3.10). Not capping -> demand a margin
        # AND a quiet period since the last release, so a surplus hovering on the
        # boundary cannot restart the export every few minutes. Both extra conditions
        # apply ONLY to starting; nothing here can delay a stand-down.
        if snapshot.solar_overflow_active:
            if solar_surplus < SOLAR_OVERFLOW_RELEASE_KWH:
                # Solar can no longer fill the battery — release, caller handles it
                return None
            # v5.90.0 NOTE — a "min-end floor on the actual trajectory" release was
            # designed for here and found to be dead by construction: the physics
            # release above fires whenever net solar < headroom to 100%, and while
            # it does NOT fire, soc + net/capacity >= 100% > any floor. With the
            # tracking factor now inside remaining_solar_kwh, THIS gate is the
            # stop-on-actuals. A mutation sweep proved the floor could never speak.
        else:
            if solar_surplus < SOLAR_OVERFLOW_ENGAGE_KWH:
                return None
            if self._overflow_dwell_blocked(snapshot):
                return None
            # v3.11 — bank first. Engage-only by design: this can delay a start and
            # can never release a running cap. See _overflow_bank_first_blocked.
            if self._overflow_bank_first_blocked(snapshot):
                return None

        # ── 3. Charge cap calculation ─────────────────────────────────────
        # Charge exactly fast enough to reach the TARGET at dusk; export everything
        # else. v3.8: the target is 90% by default, not 100% — see
        # SOLAR_OVERFLOW_TARGET_SOC_PCT for why aiming at 100% actively causes
        # clipping. Above-cap excess still charges past the target (it has nowhere
        # else to go once export is capped), so the battery routinely finishes above
        # it anyway, for free.
        target_pct  = float(snapshot.solar_overflow_target_pct)
        min_end_pct = float(snapshot.solar_overflow_min_end_pct)

        # A storm is the one time a genuinely full battery is worth clipping for.
        # The pacing stays lazy even so: if the day's solar will reach 100% unaided,
        # required_charge stays small and nothing is force-charged out of export.
        if snapshot.storm_active:
            target_pct = 100.0

        # v5.109.5: on Flux, once the rest of the day cannot clip, fill to 100% instead
        # of selling the last five points at 9.7p. See _flux_clip_risk_passed.
        fill_to_full = (not snapshot.storm_active and target_pct < 100.0
                        and self._flux_clip_risk_passed(snapshot))
        if fill_to_full:
            target_pct = 100.0

        # Floor. NOTE the dull-day case needs no guard here, and a "will the solar
        # actually reach the target?" test would be dead code: the physics gate above
        # only lets us export when net_to_battery EXCEEDS the room to 100%, so whenever
        # this method runs the day can demonstrably reach 100% — never mind the target.
        # Better still, that gate is re-evaluated every tick against remaining solar, so
        # the moment the rest of the day can no longer fill to 100% it returns None,
        # export stops and everything charges. A lower target keeps the battery lower,
        # which makes the gate bite EARLIER — the pacing change is self-limiting and the
        # end-of-day level is protected by machinery that already exists.
        #
        # So the floor's only remaining job is to stop a mis-set pref pacing to a level
        # below what the owner wants available for a power cut. A clamp does that
        # exactly, with no unreachable branches.
        # v5.135.0: a booked free hour still to come today. Pace to its START, and
        # aim below the free hour's own target by the room it can fill, so the grid
        # fills that room for nothing instead of the sun filling it and the surplus
        # being sold at 9.7p. Never unpaced while the free hour is ahead: taking the
        # whole surplus would fill exactly the room this keeps. The floor below
        # still holds, so the power-cut level is never paced away.
        hh_room_kwh, hh_hours = self._overflow_happy_hour_room(snapshot, balance)
        if hh_room_kwh > 0.0:
            fill_to_full = False
            target_pct   = (self._happy_hour_target_pct(snapshot)
                            - hh_room_kwh / snapshot.capacity_kwh * 100.0)

        target_pct = max(target_pct, min_end_pct)

        # Room up to the TARGET (not to 100%) is what sets the pacing rate. Clamped at
        # zero: at or above the target there is nothing left to pace towards, so export
        # runs at the full DNO cap and the battery simply takes the overspill.
        # Deliberately mirrors the headroom term in _overflow_physics_surplus, so a
        # target of 100 reduces to exactly the pre-v3.8 formula — the change is provably
        # a no-op when the target is left at 100 (pinned by a contract test).
        headroom_to_target = max(
            0.0,
            (target_pct - snapshot.current_soc_pct) / 100.0 * snapshot.capacity_kwh,
        )
        pace_hours, pace_label = self._overflow_pacing_hours(snapshot, hours_to_dusk)
        if hh_room_kwh > 0.0:
            pace_hours = hh_hours
            pace_label = f"the free hour at {self._clock_label(snapshot.happy_hour_next_start)}"
        pv_surplus_kw     = max(0.0, (snapshot.pv_watts - snapshot.house_load_watts) / 1000.0)

        # v5.111.0: do not pace at all once the day cannot clip. Pacing exists for
        # exactly one reason — to stop the battery filling early and throwing away
        # the afternoon above the export cap. fill_to_full is set only after
        # _flux_clip_risk_passed has walked every remaining hour of the forecast and
        # found that none of them can clip, so by construction there is nothing left
        # to pace away from and spreading the charge can only sell at the standard
        # 9.7p what the 4pm window would pay 27.7p for.
        #
        # LIVE CASE, 18-Sep-2026, the day this was written for. The clip check passed
        # at 11:53 and the target duly became 100%, but the 1.75 kWh of room was then
        # spread over the four hours to the peak: 0.43 kW in, 1.66 kW out. Cloud
        # arrived seventeen minutes later, the array fell from 2.5 kW to 1.1 kW, and
        # the battery finished the afternoon at 97.7% having sold 0.39 kWh at the
        # standard rate. Taking the whole surplus costs NOTHING when the forecast
        # holds — the surplus is still there afterwards and still exports, because
        # headroom_to_target clamps to zero at the target and the cap opens to the
        # full DNO limit — and keeps the difference when it does not. It is the
        # asymmetry this file's header already argues for, applied to the last five
        # points as well as the first ninety-five.
        #
        # GUARDED ON HEADROOM, which is the one way this could go wrong: at or above
        # the target there is no room left, so required_charge_kw MUST fall back to
        # the paced formula (which yields zero) and let export run at the full cap.
        # Without the guard a full battery would be told to absorb the whole surplus
        # and would export nothing at all.
        unpaced = bool(fill_to_full and headroom_to_target > 0.0)
        if unpaced:
            required_charge_kw = pv_surplus_kw
        else:
            required_charge_kw = headroom_to_target / max(0.5, pace_hours)

        export_kw          = min(
            max(0.0, pv_surplus_kw - required_charge_kw),
            snapshot.max_export_kw,
        )
        export_w = int(export_kw * 1000)
        cap_w    = max(
            SOLAR_OVERFLOW_MIN_CHARGE_W,
            snapshot.pv_watts - snapshot.house_load_watts - export_w,
        )

        # A cap set to the surplus MEASURED THIS TICK leaks while it is stale. The
        # limit is only rewritten when it moves by more than SOLAR_OVERFLOW_CAP_DEADBAND_W,
        # so the array climbing between ticks puts the difference on the grid at the
        # standard rate — tolerable when export is what we wanted, and self-defeating
        # here, where the whole point is that nothing leaves. Self-consumption cannot
        # charge from anything but surplus, so lifting the ceiling to the inverter's
        # own limit asks for "everything spare" and can never import.
        if unpaced:
            cap_w = max(cap_w, int(max(0.0, snapshot.inverter_max_kw) * 1000))

        return Decision(
            action          = ACTION_SOLAR_OVERFLOW,
            reason          = (
                f"Solar overflow: {balance.surplus_kwh:.1f} kWh 24h surplus | "
                f"{solar_surplus:.1f} kWh physics surplus\n"
                f"Req charge {required_charge_kw:.2f} kW to {target_pct:.0f}% target"
                + (f" (keeping {hh_room_kwh:.1f} kWh free for the free hour)"
                   if hh_room_kwh > 0.0 else
                   " (storm)" if snapshot.storm_active else "")
                + f"{' (Flux: no clip risk left today, banking to full)' if fill_to_full else ''}  |  "
                f"PV surplus {pv_surplus_kw:.2f} kW  |  "
                f"Export {export_kw:.2f} kW  |  Cap {cap_w}W\n"
                f"Battery {balance.battery_kwh:.1f} kWh  |  "
                f"Solar remaining {remaining_solar_kwh:.1f} kWh  |  "
                f"Home to dusk {remaining_home_kwh:.1f} kWh  |  "
                f"{hours_to_dusk:.1f}h to dusk"
                + ("  |  unpaced: nothing left today can clip"
                   if unpaced else
                   f"  |  paced to {pace_label} ({pace_hours:.1f}h)"
                   if pace_label != "dusk" else "")
            ),
            power_watts     = cap_w,
            export_kw       = export_kw,
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
        )

    # ================================================================
    # Flood Prevention (Night Pre-Drain)
    # ================================================================

    def _refill_day_view(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> Tuple[float, float, float]:
        """Return (solar_kwh, need_kwh, vpp_kwh) for the day that will refill the battery.

        Pre-drain happens overnight; the battery refills on the day the *next dawn*
        falls on (UK local). For a 22:00 pre-drain that's tomorrow; for a 00:25
        pre-drain it's today. Picking the wrong day was the 21-May-2026 bug.

        vpp_kwh is the Axle VPP export expected on the refill day — pro-rated
        for events that span midnight. Treated as additional demand by the
        flood-prevention gate so refill capacity isn't double-counted.

        Falls back to tomorrow values if dawn_dt is missing.
        """
        try:
            now_local = self._to_local(snapshot.now)
            if balance.dawn_dt is not None:
                dawn_local = self._to_local(balance.dawn_dt)
                if dawn_local.date() == now_local.date():
                    # review 06-12-2026: today's total BY DATE. Until the first
                    # fetch after midnight lands, corrected_today_kwh is still
                    # yesterday's. No figure for today is 0.0 here, which fails
                    # the flood gate: no forecast, no pre-drain.
                    today_kwh = self._forecast_day_kwh(snapshot, now_local.date())
                    return (
                        today_kwh if today_kwh is not None else 0.0,
                        balance.need_24h_kwh,
                        snapshot.vpp_today_kwh,
                    )
        except Exception:
            pass
        return (
            balance.tomorrow_solar_kwh,
            balance.tomorrow_need_kwh,
            snapshot.vpp_tomorrow_kwh,
        )

    def _refill_day_label(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> str:
        """Human-readable label ("Today" or "Tomorrow") for the refill day."""
        try:
            now_local = self._to_local(snapshot.now)
            if balance.dawn_dt is not None:
                dawn_local = self._to_local(balance.dawn_dt)
                if dawn_local.date() == now_local.date():
                    return "Today"
        except Exception:
            pass
        return "Tomorrow"

    @staticmethod
    def _to_local(dt: datetime) -> datetime:
        """Convert dt to UK local time; handle naive datetimes as already local.

        WAS pytz-only (fixed v5.55.3): without pytz the `except Exception`
        returned dt UNCONVERTED, so every caller silently compared a UTC clock
        against local wall-clock windows — an hour out for the whole of BST.
        """
        return _to_london(dt)

    @classmethod
    def _clock_label(cls, dt: datetime) -> str:
        """A time as a person says it: "2pm", "2:30pm", "noon". v5.135.0."""
        local = cls._to_local(dt)
        if local.hour == 12 and local.minute == 0:
            return "noon"
        hour   = local.hour % 12 or 12
        suffix = "am" if local.hour < 12 else "pm"
        return (f"{hour}{suffix}" if local.minute == 0
                else f"{hour}:{local.minute:02d}{suffix}")

    @staticmethod
    def _flood_floor_pct(snapshot: ManagerSnapshot) -> float:
        """Lowest SOC % an overnight flood drain may reach (3.16).

        FLOOD_PREV_TARGET_PCT, raised by the storm/seasonal dawn target and, on Flux,
        by the cheap-window minimum (FLUX_CHARGE_MIN_PCT): selling below it at the
        night export rate only for 02:00 to buy it back at the cheap import rate is
        a loss. Other tariffs are unchanged.
        """
        floor = max(FLOOD_PREV_TARGET_PCT, snapshot.dawn_target_pct)
        if snapshot.tariff.tariff_key == TARIFF_FLUX:
            floor = max(floor, FLUX_CHARGE_MIN_PCT)
        return floor

    def _check_flood_prevention(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> Optional[Decision]:
        """Overnight pre-drain to create headroom for peak solar absorption.

        On high-SOC nights before very sunny days, the battery fills early in the
        morning and cuts off daytime export at the DNO limit (4 kW). Pre-draining
        to FLOOD_PREV_TARGET_PCT creates enough capacity to absorb the full peak
        surplus, so export runs at the DNO cap continuously rather than being choked
        off when the battery tops out.

        Example (25-Apr): SOC 70%, tomorrow forecast 68 kWh vs 22 kWh need.
          Without pre-drain: battery fills ~13:00 → export stops → ~5 kWh clipped.
          With pre-drain: 70% → 40% overnight = 10.5 kWh exported (~£1.26 @ 12p),
          then 4 kW export runs uninterrupted 10:00–18:00 through peak hours.

        Conditions:
          - Nighttime only (daytime handled by solar overflow)
          - Export MPAN active
          - tomorrow_solar >= FLOOD_PREV_FORECAST_MULT × tomorrow_need (safe to refill, no reimport risk)
          - Current SOC >= FLOOD_PREV_SOC_THRESHOLD_PCT (worth draining)
          - Effective target < threshold (storm resilience floor not too high)

        Storm/seasonal floor is respected: if dawn_target_pct (raised by storm watch
        or seasonal buffer) is above FLOOD_PREV_TARGET_PCT, the higher floor is used.
        If the floor reaches the trigger threshold the method returns None — no point
        draining a few percent when storm resilience dominates.

        plugin.py ACTION_START_EXPORT handler sets the hardware discharge cutoff
        register (HOLD_ESS_DISCHARGE_CUTOFF) to target_soc_pct so the battery stops
        automatically. The cutoff is reset to health_floor on return to self-consumption.
        """
        # Nighttime only — daytime export handled by solar overflow. The gate MATH
        # lives in _compute_flood_preview; here we apply the nighttime guard and turn a
        # would_fire=True preview into an actionable START_EXPORT decision.
        if balance.is_daytime:
            return None

        preview = self._compute_flood_preview(snapshot, balance)
        if not preview["would_fire"]:
            return None

        effective_target  = preview["effective_target_pct"]
        refill_solar_kwh  = preview["refill_solar_kwh"]
        refill_need_kwh   = preview["refill_need_kwh"]
        refill_vpp_kwh    = preview["refill_vpp_kwh"]
        refill_demand_kwh = preview["refill_demand_kwh"]
        export_kwh        = preview["expected_export_kwh"]
        revenue_gbp       = preview["expected_revenue_gbp"]
        refill_label      = preview["refill_label"]
        # 3.16 (review 02-10-2026): the rate the revenue was worked out at, not a
        # hard-coded "12p" (Flux exports at 9.7p overnight).
        rate_p            = _export_rate_p(snapshot)

        if refill_vpp_kwh > 0.01:
            demand_str = (
                f"{refill_demand_kwh:.1f} kWh = house {refill_need_kwh:.1f} "
                f"+ Axle {refill_vpp_kwh:.1f}"
            )
        else:
            demand_str = f"{refill_demand_kwh:.1f} kWh"
        return Decision(
            action          = ACTION_START_EXPORT,
            reason          = (
                f"Flood prevention: SOC {snapshot.current_soc_pct:.1f}% to "
                f"{effective_target:.0f}% ({export_kwh:.1f} kWh @ {rate_p:.1f}p = "
                f"~\u00a3{revenue_gbp:.2f}). "
                f"{refill_label} {refill_solar_kwh:.1f} kWh forecast "
                f">= {FLOOD_PREV_FORECAST_MULT:.0f}x need ({demand_str}) "
                f"- solar refills without reimport. "
                f"Lower dawn SOC sustains DNO-capped export through peak hours"
            ),
            power_watts     = int(snapshot.max_export_kw * 1000),
            target_soc_pct  = effective_target,
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
        )

    def _compute_flood_preview(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> dict:
        """Pure flood-export gate evaluation — NO nighttime guard, NO side effects.

        Single source of truth for the flood-prevention gate. _check_flood_prevention
        applies the nighttime guard and builds the START_EXPORT Decision from this.
        Until 5.155.1 the plugin also wrote the returned dict to a file for a script
        that has since been retired.

        Conditions (same algebra _check_flood_prevention used before, minus daytime):
          - Export MPAN active
          - refill_solar >= FLOOD_PREV_FORECAST_MULT × (refill_need + refill_vpp)
          - effective_target < FLOOD_PREV_SOC_THRESHOLD_PCT (storm floor leaves headroom)
          - current SOC > effective_target (something to drain)
          - current SOC >= FLOOD_PREV_SOC_THRESHOLD_PCT (worth draining)

        would_fire answers "would the gate drain the battery if it were night now,
        with the current forecast and SOC". The daytime guard is the caller's.
        """
        refill_solar_kwh, refill_need_kwh, refill_vpp_kwh = self._refill_day_view(
            snapshot, balance
        )
        refill_demand_kwh  = refill_need_kwh + refill_vpp_kwh
        gate_threshold_kwh = FLOOD_PREV_FORECAST_MULT * refill_demand_kwh
        ratio              = (refill_solar_kwh / refill_demand_kwh) if refill_demand_kwh > 0 else 0.0
        effective_target   = self._flood_floor_pct(snapshot)
        soc                = snapshot.current_soc_pct

        # refill_demand_kwh > 0 required: with demand 0 (user enters 0 in both
        # weekday/weekend kWh fields) the threshold is 0.0 and ANY forecast —
        # including zero sun — would authorise a pre-drain. No demand estimate
        # means no evidence the battery can refill, so the gate fails safe.
        forecast_gate_pass = (refill_demand_kwh > 0
                              and refill_solar_kwh >= gate_threshold_kwh)
        target_headroom_ok = effective_target < FLOOD_PREV_SOC_THRESHOLD_PCT
        soc_gate_pass      = (soc >= FLOOD_PREV_SOC_THRESHOLD_PCT) and (soc > effective_target)
        would_fire         = bool(
            snapshot.export_enabled
            and forecast_gate_pass
            and target_headroom_ok
            and soc_gate_pass
        )
        export_kwh = (
            max(0.0, (soc - effective_target) / 100.0 * snapshot.capacity_kwh)
            if would_fire else 0.0
        )
        return {
            "refill_label":         self._refill_day_label(snapshot, balance),
            "refill_solar_kwh":     round(refill_solar_kwh, 2),
            "refill_need_kwh":      round(refill_need_kwh, 2),
            "refill_vpp_kwh":       round(refill_vpp_kwh, 2),
            "refill_demand_kwh":    round(refill_demand_kwh, 2),
            "gate_mult":            FLOOD_PREV_FORECAST_MULT,
            "gate_threshold_kwh":   round(gate_threshold_kwh, 2),
            "ratio":                round(ratio, 3),
            "soc_threshold_pct":    FLOOD_PREV_SOC_THRESHOLD_PCT,
            "target_pct":           FLOOD_PREV_TARGET_PCT,
            "effective_target_pct": round(effective_target, 1),
            "current_soc_pct":      round(soc, 1),
            "export_enabled":       bool(snapshot.export_enabled),
            "forecast_gate_pass":   bool(forecast_gate_pass),
            "soc_gate_pass":        bool(soc_gate_pass),
            "target_headroom_ok":   bool(target_headroom_ok),
            "would_fire":           would_fire,
            "expected_export_kwh":  round(export_kwh, 2),
            "expected_revenue_gbp": round(export_kwh * _export_rate_p(snapshot) / 100.0, 2),
        }

    def compute_flood_preview(self, snapshot: ManagerSnapshot) -> dict:
        """The flood-export gate for a snapshot, balance and all, with no side effects.
        Nothing in the plugin calls it since 5.155.1; the tests judge the gate by it."""
        balance = self._calculate_24h_balance(snapshot)
        return self._compute_flood_preview(snapshot, balance)

    def _continue_flood_prevention(
        self, snapshot: ManagerSnapshot, balance: SufficiencyBalance
    ) -> Decision:
        """Decide whether to continue or stop an in-progress flood prevention pre-drain.

        Called from evaluate() when export_active=True and flood_prev_target_soc > 0.
        Returns ACTION_START_EXPORT (idempotent — plugin.py skips if already exporting)
        to continue, or ACTION_SELF_CONSUMPTION to stop and clean up.

        Stopping triggers plugin.py's prev_export → SELF_CONSUMPTION branch which:
          - calls set_self_consumption()
          - resets HOLD_ESS_DISCHARGE_CUTOFF to health_floor
          - clears flood_prev_target_soc in the store
        """
        target = snapshot.flood_prev_target_soc

        # Export disabled mid-drain (storm override / power-cut lockout forced
        # export_enabled False after the drain started) — that safety gate must
        # win, exactly as it does for the VPP override above. Without this a
        # calm-night drain to 40% keeps exporting the storm reserve on the night
        # a power cut is most likely. Stopping routes through plugin.py's
        # prev_export → SELF_CONSUMPTION branch, which resets the hardware
        # discharge cutoff and clears the flood target.
        if not snapshot.export_enabled:
            return Decision(
                action      = ACTION_SELF_CONSUMPTION,
                reason      = (
                    f"Flood prevention: aborting - export disabled mid-drain "
                    f"(storm/lockout) at SOC {snapshot.current_soc_pct:.1f}%"
                ),
                dawn_viable = True,
            )

        # A storm override may have raised dawn_target_pct above the drain target
        # after the drain started — never drain below the higher of the two.
        # 3.16: and never below the Flux cheap-window minimum, so a drain started
        # by an older version (target 40%) stops there too.
        effective_stop = max(target, self._flood_floor_pct(snapshot))

        # Dawn broke — stop now; ACTION_SOLAR_OVERFLOW first-entry handles cutoff reset
        if balance.is_daytime:
            return Decision(
                action      = ACTION_SELF_CONSUMPTION,
                reason      = (
                    f"Flood prevention: stopping at dawn (SOC {snapshot.current_soc_pct:.1f}%, "
                    f"target {target:.0f}%) - daytime solar will continue charging"
                ),
                dawn_viable = True,
            )

        # Target SOC reached — hardware cutoff will have stopped the discharge;
        # confirm and return to self-consumption. effective_stop (not the raw
        # target) so a mid-drain storm override's raised floor ends the drain
        # early rather than draining through the mandated reserve.
        if snapshot.current_soc_pct <= effective_stop:
            return Decision(
                action      = ACTION_SELF_CONSUMPTION,
                reason      = (
                    f"Flood prevention: target {effective_stop:.0f}% reached "
                    f"(SOC {snapshot.current_soc_pct:.1f}%) - returning to self-consumption"
                ),
                dawn_viable = True,
            )

        # Conditions changed (rare): refill day is no longer abundantly sunny — abort.
        # Includes any newly-announced Axle VPP export on the refill day.
        refill_solar_kwh, refill_need_kwh, refill_vpp_kwh = self._refill_day_view(
            snapshot, balance
        )
        refill_demand_kwh = refill_need_kwh + refill_vpp_kwh
        if (refill_demand_kwh <= 0
                or refill_solar_kwh < FLOOD_PREV_FORECAST_MULT * refill_demand_kwh):
            refill_label = self._refill_day_label(snapshot, balance)
            vpp_note = f" + Axle {refill_vpp_kwh:.1f}" if refill_vpp_kwh > 0.01 else ""
            return Decision(
                action      = ACTION_SELF_CONSUMPTION,
                reason      = (
                    f"Flood prevention: aborting - {refill_label.lower()} forecast "
                    f"{refill_solar_kwh:.1f} kWh no longer >= "
                    f"{FLOOD_PREV_FORECAST_MULT:.0f}x need "
                    f"({refill_demand_kwh:.1f} kWh{vpp_note})"
                ),
                dawn_viable = True,
            )

        # Still nighttime, above target, sunny forecast — continue pre-drain
        # ACTION_START_EXPORT is idempotent: plugin.py's `if not prev_export` guard
        # skips the Modbus calls when export is already running, so no register noise.
        return Decision(
            action          = ACTION_START_EXPORT,
            reason          = (
                f"Flood prevention in progress: SOC {snapshot.current_soc_pct:.1f}% to "
                f"{effective_stop:.0f}% target "
                f"({snapshot.current_soc_pct - effective_stop:.1f}% remaining)"
            ),
            power_watts     = int(snapshot.max_export_kw * 1000),
            target_soc_pct  = effective_stop,
            dawn_viable     = True,
            soc_at_dawn_kwh = balance.battery_at_dawn_kwh,
        )

    # ================================================================
    # Helpers
    # ================================================================

    @staticmethod
    def _time_in_window(time_str: str, start_str: str, end_str: str) -> bool:
        """Check if HH:MM falls within start–end window. Handles overnight windows."""
        def to_min(t):
            h, m = t.split(":")
            return int(h) * 60 + int(m)

        t     = to_min(time_str)
        start = to_min(start_str)
        end   = to_min(end_str)

        if start <= end:
            return start <= t < end
        else:
            return t >= start or t < end   # overnight window

    @staticmethod
    def _window_is_after_its_own_dawn(window_dt: datetime, dawn_times: dict,
                                      window_day: Optional[str]) -> bool:
        """True only when the window opens at or after the dawn of ITS OWN night.

        window_day is the window's LOCAL date (YYYY-MM-DD), the key dawn_times uses.
        With no dawn known for that night the answer is False: an unknown sunrise
        must not hold an import on its own. 18-Oct-2026.
        """
        if window_day is None:
            return False
        own_dawn = dawn_times.get(window_day)
        if own_dawn is None:
            return False
        return window_dt >= own_dawn

    @staticmethod
    def _next_window_start(now: datetime, window_start_str: str) -> Optional[datetime]:
        """Return the next occurrence of a LOCAL (Europe/London) HH:MM window
        start, expressed in `now`'s own timezone.

        window_start_str is the local-time cheap-window boundary (Go/Flux/iGo).
        Building it naively against a UTC `now` would be an hour off in BST and
        schedule the import at the wrong instant — so do the arithmetic in local
        time, then convert the result back to now's tz.
        """
        try:
            h, m = window_start_str.split(":")
            h, m = int(h), int(m)
        except (ValueError, AttributeError):
            return None
        # WAS pytz-only with a silent "UTC == local" fallback (fixed v5.55.3),
        # which scheduled the cheap-window import an hour out for all of BST.
        local_now = _to_london(now) if now.tzinfo else _london_localise(now)
        if local_now is not None:
            local_naive_now = local_now.replace(tzinfo=None)
            cand_naive      = local_naive_now.replace(
                hour=h, minute=m, second=0, microsecond=0
            )
            if cand_naive <= local_naive_now:
                cand_naive += timedelta(days=1)
            # _london_localise resolves the DST gap/fold on whichever library
            # is present — the one operation the two APIs disagree about.
            candidate = _london_localise(cand_naive)
            if candidate is not None:
                return candidate.astimezone(now.tzinfo) if now.tzinfo else cand_naive

        # No tz database at all: fall back to the original naive behaviour.
        candidate = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate

