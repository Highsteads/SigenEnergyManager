#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    flux_strategy.py
# Description: The Octopus Flux planner. Pure stdlib. Published paired rates, a
#              solar forecast, a household profile, event commitments and one
#              battery observation in; one decision, or a refusal, out.
# Author:      CliveS & Claude Opus 5 (1M context); v2.1-2.7 Claude Opus 5.5; v2.8-2.9 Claude Sonnet 5.5;
#              v2.9.1-2.12 Claude Opus 5.5
# Date:        16-09-2026; v2.1 22-09-2026; v2.2 24-09-2026; v2.3 26-09-2026;
#              v2.4 and v2.5 27-09-2026; v2.6 28-09-2026; v2.7 29-09-2026;
#              v2.8 and v2.9 30-09-2026; v2.9.1 and v2.10 01-10-2026; v2.11 02-10-2026;
#              v2.12 02-10-2026
#              2.13: Codex GPT-6, 26-10-2026 (4:58am charging deadline)
#              2.14: Claude Opus 5.5, 30-10-2026 (a normal night may store up to 100%)
#              2.15: Claude Opus 5.5, 01-11-2026 (a measured 0 tracking factor is kept)
#              2.16: Claude Opus 5.5, 02-11-2026 (the night charge keeps a 4 kWh margin)
#              2.17: Claude Opus 5.5, 03-11-2026 (a late charge is not one that will not fit)
#              2.18: Claude Opus 5.5, 03-11-2026 (the peak sale keeps a margin for the night)
#              2.20: Claude Opus 5.5, 29-11-2026 (the household's weekly routine)
#              2.21: Claude Opus 5.5, 04-12-2026 (a stopped peak sale restarts at 1 kWh)
#              2.22: Claude Opus 5.6, 22-12-2026 (a sentence is not logged in and out)
# Version:     2.22
#
# v2.22 (SigenEnergyManager 5.154.1, CliveS 22-12-2026): the charging line was logged 17
# times in seven minutes from 02:59, 11 times on 3-Dec and 9 on 4-Dec and 11-Dec. The note
# carries "About 0.5 kWh of it cannot be bought in the time left" once the shortfall reaches
# MIN_TRADE_KWH. The battery reports its charge in steps of 0.1%, 0.035 kWh here, so a
# shortfall growing more slowly than that crosses the threshold and back many times. Each
# crossing changed the wording, and the guard compared a note only with the one before it.
# note_to_log() remembers every note logged while the inverter is asked for the same thing.
#
# v2.21 (SigenEnergyManager 5.150.6, CliveS 04-12-2026): "fix the flip-flopping at the
# 0.5 kWh threshold". The planner kept no record of its last decision, so a sale that
# had run the spare down under MIN_TRADE_KWH restarted as soon as the house used a
# little less than forecast. The caller now passes back when the sale stopped
# (sale_paused_at, from FluxDecision.sale_tail), and inside that same peak the sale
# restarts only from MIN_RESTART_KWH. The first sale of a peak still starts at 0.5 kWh.
#
# v2.20 (SigenEnergyManager 5.150.0, CliveS 29-11-2026): THE HOUSEHOLD'S WEEKLY ROUTINE.
# "washing and tumble drier is usually done in the morning and the roast dinner between
# 13:30/14:00 to 15:30/16:00". The learned Sunday curve averages 17 Sundays, so a wash
# done on some of them is spread thin: on 29-Nov the 2am charge stopped at 84% for a
# 12-1pm free hour, and a morning wash would have left the battery at about 54% at
# midday, more than one free hour at the 10 kW charge limit can put back. A
# RoutineLoad names a weekday, a half-hour-aligned span and the extra kWh it brings;
# HalfHourProfile then never plans that span below the blended curve plus that extra.
# A floor rather than an addition, so a span the learned curve already carries (the
# roast mostly is) is not counted twice. WalkResult.free_house_kwh is the house load
# a free-import window serves, so the booking can tell a free hour over the roast
# from one over an empty kitchen.
#
# v2.19 (SigenEnergyManager 5.145.0, CliveS 06-11-2026): A DULL DAY FILLS THE BATTERY.
# "if the solar for the day is less than 10kw fill the battery full between 2-5am".
# On a day forecast under DULL_DAY_FILL_PV_KWH the sun cannot fill the battery, and
# the house draws on it until 9-10am, so the 02:00-05:00 charge now buys to the
# ceiling rather than to the sized need. The test uses the forecast as published
# (bias-corrected), not the CHARGE_PV_FACTOR-scaled one. A booked free hour still
# keeps its room. 3 to 5 Nov 2026 closed at 94-98% on 5-8 kWh forecasts; 15 Oct
# (8.1 kWh) closed at 84%, 20 Oct (5.7 kWh) at 89% and 1 Nov (4.9 kWh) at 79%.
#
# v2.12 (review 02-10-2026), four faults found by replaying the planner:
#   * event_cover took "the peak" as the NEXT 4pm after now, which is tomorrow's once
#     16:00 has passed, so a 5pm Axle event stopped counting as in the peak and the
#     cover bought the whole evening (about 12 kWh) at the peak price. It now uses
#     the peak on the event's own day; inside it, it buys only for the event itself.
#   * The peak sale with no Saving Session flipped export / hand back every tick on
#     a sunny afternoon (104 changes 16:00-19:00): the sale stopped under
#     MIN_TRADE_KWH, the manager banked the roof, the spare came back. A sale that
#     has run the spare under the threshold now keeps the inverter and runs the
#     house, so the roof is sold rather than banked. At or below the sell floor the
#     roof is still banked for the evening.
#   * walk() counted a step straddling no_charge_until (19:00) as wholly unbanked,
#     so the export floor rose about 0.9 kWh through each half-hour and fell back at
#     the next; it now banks the step's share after the boundary.
#   * The 02:00-05:00 charge used MIN_TRADE_KWH as its stop test and stopped about
#     0.5 kWh short of its own target every night. It now runs to the cutoff.
#
# v2.10.2 (SigenEnergyManager 5.131.1): note_control_key no longer keys on the discharge
# floor, so a floor moving a point at a time through a sale is not a new log line.
#
# v2.10.1 (SigenEnergyManager 5.130.1): _minimum_charge checks the minimum is reachable
# even when the plan's own target is above it (it returned no shortfall at 40% with five
# minutes and 1 kW left, about 3.4 kWh short), and raises a smaller plan power to what the
# minimum needs, within the same headroom.
#
# v2.10 (SigenEnergyManager 5.130.0) makes the 50% minimum hold when Flux cannot plan.
#   * 1-Oct-2026: Octopus published October's Flux IMPORT prices but no EXPORT price
#     after 00:00 BST (every region; the account's export agreement is still
#     FLUX-EXPORT-23-02-14, open-ended). derive_bands rightly refused, Flux deferred all
#     night, and the ordinary manager bought to its own household target (44%) and then
#     ran the house from the battery until 5am. The rule now has ONE owner,
#     cheap_window_minimum_pct(), read by this planner and by the manager's fallback.
#   * bands_problem() says WHICH side is missing and from when, instead of "could not be
#     read as a contiguous Flux shape".
#   * _minimum_charge sized its power on at least 15 minutes left, so at 04:55 it asked
#     for a third of what five minutes needed. It now uses the real time left, and
#     reports the part it cannot reach (minimum_shortfall_kwh) instead of staying silent.
#
# v2.9.1 (SigenEnergyManager 5.129.1) carry_forward_spans(). 1-Oct-2026: Octopus
# published October's Flux import prices but no export price after midnight BST (every
# region), so derive_bands refused and Flux planned nothing all day, with a 4pm-7pm sale,
# a Saving Session and an Axle event due. CliveS: "if there are none, like no export
# prices then we use the existing figures until it is updated". A side whose published
# schedule stops short of the other side's is extended by repeating its last published
# day, wall clock to wall clock, until Octopus publishes the real one. The caller says so
# in the log; derive_bands' shape and single-price checks still apply to the result.
#
# v2.9 (SigenEnergyManager 5.129.0) raises the 02:00-05:00 charge to at least
# CHARGE_MIN_PCT (50%) every night, except on a day with a booked free hour, which
# wants the room. CliveS, 30-Sep-2026: "we are not filling the battery and then
# unable to export for the full 3 hours because of this, with the solar obviously
# being wrong i want the battery to be topped up to at least 50% every night on cheap
# rate". On 30-Sep the forecast was 31 kWh and the day brought 19, the battery left
# the cheap window at 42% and sold 2 kWh of a possible 12 before the session. Replayed
# over 161 recorded days: the floor acts on about a fifth of them and costs £4.31
# (about £10 a year: energy bought at 14.6p whose room the sun then fills and sells at
# 9.7p); 40% cost £1.52 and 60% £12.72. On 30-Sep it buys 2.9 kWh more and sells 2.7
# more at the peak (+33p). In winter the charge is already near 100%.
#
# v2.8 (SigenEnergyManager 5.128.1) fixes two faults in the v2.6 session-first sale.
#   * (Found by reading the code while chasing the fault below, not on a live day.) The
#     holdback reserved 4 kWh for a session although an Axle event over the same hour
#     already had its own 4 kWh out of the sale (they export the same kWh once). The
#     holdback now subtracts the export commitments that cover the priority window.
#   * (Live, 30-Sep-2026, a Saving Session at 18:00, no Axle event that day.) While a
#     window was being held for, a sale that dropped under MIN_TRADE_KWH handed
#     the inverter back to the manager, which banked the roof's surplus, which put the
#     spare back over the threshold, so the sale started again: 12 times in 33 minutes
#     (16:43-17:16). While holding for a window the planner now keeps the inverter and
#     runs the house (the roof's surplus goes out at the peak rate) instead of handing
#     back, so there is nothing to bank and nothing to flip.
#
# v2.7 (SigenEnergyManager 5.128.0) sizes the 02:00-05:00 charge on 80% of the solar
# forecast, all year (CHARGE_PV_FACTOR). On 29-Sep-2026 the forecast said about 15 kWh
# and the day brought 11, so the battery reached 4pm at 65% and the peak sale ran out
# at 17:46 with 7 kWh sold of a possible 12. Replayed over every recorded day (161, 19
# Apr to 28 Sep): planning on 80% sold 31 kWh more at the peak, left the sale short on
# 5 days instead of 15, bought nothing in the day, and earned the same (+£2.34), because
# a kWh sold at the peak (+10p) outweighs one whose sunshine then goes out at 9.7p (-6p).
# A learned per-forecast-size factor earned no more. In winter the charge reaches 100%
# anyway. CliveS, 29-Sep-2026: "yes set it to 80% all year". The rest of the planner
# (the peak sale, the Axle cover) still reads the forecast as it stands.
#
# v2.6 (SigenEnergyManager 5.127.0) lines the peak sale up with a joined Saving
# Session (inputs.sale_priority). A session has no energy of its own on Flux
# (5.126.0); it rides the 4pm-7pm sale. But on a winter day the spare runs out
# after about 90 minutes at the 4 kW limit, so a 5:30pm session got 1.4 kWh of a
# 7 kWh sale. Before a session starts the sale now sells only what is spare
# beyond what the session can take at the limit, and the battery runs the house
# meanwhile; in the session it sells at the limit; afterwards as before. With
# enough spare for the whole peak nothing changes. CliveS, 28-Sep-2026: "yes line
# the peak sale up with the session".
#
# v2.5 (SigenEnergyManager 5.124.0) removes the run-up hold altogether. CliveS,
# 27-Sep-2026: "at no point during the day should the battery be stopped, there is
# no reason to do so, if we cant export for the 3 hours due to lack of battery then
# dont export." Outside 02:00-05:00 the planner never stops the battery running the
# house; the peak sells only what is spare above the house's need to 02:00, and
# sells nothing when nothing is.
#
# The one daytime import besides free hours (CliveS, same day): an Axle event
# the battery cannot cover. `event_cover` works out whether the battery, running
# the house as forecast, reaches the event (or the 4pm peak, if the event falls
# in it, so the energy is bought at the day rate) holding the event plus the
# house until 02:00 above the reserve. If not, it names how much to buy and the
# latest time to start, so the purchase is as small and as late as it can be.
# The 02:00-05:00 charge already counts an event announced by then.
#
# v2.4 (SigenEnergyManager 5.123.0) holds the battery before the peak only for the
# energy the peak could actually sell. The hold compared prices and nothing else,
# so on 27-Sep-2026 it stopped a 93% battery from 3pm to 4pm and the house imported
# at 24.4p, although a 4 kW export cap sells about 12 kWh in three hours and the
# battery held nearly three times that plus the evening. Every kWh held there was
# never sold; it waited for the night. The run-up now works out what the battery
# will reach 4pm with if it keeps running the house, against what the peak sale
# and the house until 2am need, and holds only while it would fall short. Judged
# again every tick, so a small shortfall holds briefly and then lets go.
#
# v2.3 (SigenEnergyManager 5.114.0) does not export in the peak on a day the manager has
# bought at the day rate (inputs.day_rate_import_today). CliveS, 26-Sep-2026: 24.4p in
# against 27.7p out gains nothing once the round trip and wear are paid. The battery runs
# the house through the peak instead, which is what the day-rate purchase was for.
#
# v2.2 (SigenEnergyManager 5.113.0) stops the overnight charge buying energy to
# sell at the peak that the sun would have displaced. On 21 and 23 Sep-2026 it
# bought 15.4 and 15.9 kWh at 14.6p on forecasts of 15.6 and 17.8 kWh; the days
# brought 31.5 and 23.4, the battery was full by 11:03 and 12:33, and 13.0 and
# 7.4 kWh left before 4pm at the 9.7p day export rate. The 4pm-7pm sale was
# 11.8 kWh on both, the same as on days that bought nothing, because a 4 kW
# export limit sells about 12 kWh in three hours whatever is in the battery.
# So a resale purchase is now limited twice: to what the peak can sell beyond
# what the sun leaves there anyway, and to what a SUNNIER-than-forecast day
# would not push back out (spill, or a free Happy Hour it would crowd out).
# The household's own charge is untouched and still sized on the forecast.
#
# v2.1 (SigenEnergyManager 5.112.0) puts a booked Weekend Happy Hour INTO the
# walk. It had been handed over as an "import" commitment since 5.109 and never
# read, so the 02:00-05:00 charge filled the battery the free hour needed empty.
# The walk now lets the grid serve the house and fill the battery for nothing
# inside such a window, and counts the sunshine that finds no room (spill), so
# a caller can tell a free hour that is worth booking from one that would only
# push the day's own solar out to the grid.
#
# v2.0 answers the Codex review (docs/flux-codex-review-required.md):
#   * the energy budget is CHRONOLOGICAL — a half-hourly simulation in UTC, not a
#     day-total subtraction. A sunny afternoon cannot supply a 06:00 load;
#   * event commitments (Axle, Octopus) are reserved energy, not just an owner flag;
#   * two floors, not one: what may be EXPORTED is not what the house may CONSUME;
#   * one-way efficiencies whose product is the configured round trip;
#   * strict input validation — NaN, bools-as-numbers, negative ages and future
#     observations are refused;
#   * all integration walks UTC and indexes local buckets, so a clock change
#     neither skips nor invents a half-hour.
#
# Order of precedence in every decision: reserve floor > event commitments >
# household demand > discretionary trading. Anything missing is a defer.

from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta, timezone
import math
import re
from typing import Mapping, Optional, Tuple


# --- The structural Flux clock. Also pinned in flux_execution._valid_target;
# derive_bands refuses to plan if the published rates disagree with it. ---
FLUX_CHEAP_START = time(2, 0)
# The most a normal night stores, counting free-hour room. 5.134.0 set 95; 5.140.1 lifts it
# to 100 (CliveS, 30-Oct-2026). The charge is still sized on what the day needs and leaves
# room for forecast solar, so this only bites on a dull day. Simulated on October with the
# solar scaled to winter levels: £2 to £5 a month better, nothing lost to the export limit,
# and 25p better on October as it was. A warning always fills (FluxInputs.storm_fill).
NIGHTLY_CHARGE_PCT = 100.0
FLUX_CHEAP_END   = time(5, 0)
# Control stops early; tariff validation and pricing still use the full cheap band.
FLUX_CHARGE_END  = time(4, 58)
FLUX_PEAK_START  = time(16, 0)
FLUX_PEAK_END    = time(19, 0)

# Remote EMS modes the executor accepts.
EMS_SELF_CONSUMPTION = 2
EMS_CHARGE_GRID      = 3
EMS_DISCHARGE_PV     = 5

MODE_CHARGE       = "charge"
MODE_HOLD         = "hold"
MODE_SUPPLY_HOUSE = "supply_house"
MODE_EXPORT       = "export"
MODE_SOLAR        = "solar"          # hand back to the existing manager

# The resting state, about 19 hours a day. Still the decision's reason (the
# status state and the dashboard show it); the plugin does not log it.
OUTSIDE_WINDOWS_REASON = (
    "outside the Flux windows - the battery runs the house, and self "
    "consumption and solar overflow are the existing manager's job, "
    "so Flux is not holding the inverter")
MODE_DEFER        = "defer"          # something is missing — touch nothing

MAX_DECISION_MINUTES   = 25          # executor allows 30
MIN_ARBITRAGE_MARGIN_P = 1.0
DEFAULT_WEAR_P_PER_KWH = 5.0
DEFAULT_RESERVE_PCT    = 15.0        # this house's reserve; the dialog's default is the same

# 36 hours, not 3 (5.132.3). The prices are published as long-lived spans that carry
# their own valid_from / valid_to, so an old fetch is not an old price. CliveS,
# 18-Oct-2026: "if you cannot get a price then use the last known price until a
# update arrives". Three hours stopped the Flux controller after one slow morning.
MAX_RATES_AGE_S     = 36 * 3600
MAX_FORECAST_AGE_S  = 3 * 3600
MAX_TELEMETRY_AGE_S = 120
MAX_PROFILE_AGE_S   = 7 * 86400      # rebuilt daily; a week old is a fault
MAX_FLOW_AGE_S      = 120            # power flows, for site headroom

# How much sunnier than forecast a day is assumed to be when deciding what to BUY
# for resale (v2.2). Measured 24-Sep-2026 over the last 90 forecast/actual pairs
# in openmeteo_accuracy_records.json: actual/forecast median 0.95, 75th
# percentile 1.12, 90th 1.32, worst 2.02 (21-Sep). A kWh displaced loses about
# 14.6p - 9.7p plus losses; a kWh not bought forgoes the 10.1p margin, so the
# guard sits near the 90th percentile rather than at the worst case.
#
# WHAT IT MULTIPLIES (review 06-12-2026, finding 33). Since v2.7 the charge plan
# hands this guard the forecast already dimmed by CHARGE_PV_FACTOR, so the
# "brighter day" it tests is pv.scaled(CHARGE_PV_FACTOR * RESALE_PV_OPTIMISM):
# 0.8 x 1.35 = 1.08 times the published forecast, not 1.35 times, and below the
# 75th percentile (1.12) measured above. That was done knowingly (the v2.7 header:
# the charge is sized on a dimmer day, and CliveS accepted that a bright surprise
# costs a little) and test_flux_strategy pins it. The v2.7 replay of 161 days ran
# this compounded code and earned the same as before. Making the guard read the
# published forecast again (or setting this to 1.35 / 0.8) buys less for resale
# on bright nights and changes what the 2am charge buys: re-run the replay first.
RESALE_PV_OPTIMISM       = 1.35
RESALE_SPILL_TOLERANCE   = 0.2          # kWh of displaced energy ignored
MIN_TRADE_KWH            = 0.5
# v2.21: once the peak sale has stopped for being under MIN_TRADE_KWH, it starts again
# in the same peak only from this much spare. On 04-12-2026 the spare hovered at 0.5 to
# 0.8 kWh after 6pm (the house used a little less than forecast) and the sale stopped
# and started five times in 22 minutes.
MIN_RESTART_KWH          = 1.0
# v2.7: the 02:00-05:00 charge plans on this share of the solar forecast (see header).
CHARGE_PV_FACTOR         = 0.8
# v2.9: and never leaves the cheap window below this level (see header).
CHARGE_MIN_PCT           = 50.0
# v2.16: kept in the battery on top of the sized charge, where the sun leaves room.
# CliveS, 02-Nov-2026: 2 November's charge stopped at 81% and left about 1.5 kWh above
# the reserve at the next 2am, "which is too little". A fill to 100% every night was
# £9.31 worse on October, so the charge stays sized and this is the buffer.
CHARGE_MARGIN_KWH        = 4.0
# Below this a shortfall rounds to "0.0 kWh" in the log, so it is not reported.
MIN_REPORTED_KWH         = 0.05
# Kept above the reserve at 2am by an Axle cover (5.125.4). CliveS, 28-Sep-2026:
# Axle pays about £1/kWh and the dearest import is about 30p, so buying a little
# too much to support an event is fine; running out before 2am should not happen.
COVER_MARGIN_KWH         = 1.0
# Kept above the reserve at 2am by the PEAK SALE (v2.18). The sale stopped exactly at
# "reserve at 2am", and the night ran under it: 8 of the 10 nights to 3-Nov-2026 fell
# to 15-19% before the cheap window, worst ordinary night 16.5% (31-Oct), 3.5 points
# or 1.2 kWh short, from a 7pm-2am draw a little over the profile plus the sale
# ending a point under its floor. Costs the trade margin on 1.2 kWh, about 13p a
# night. The house floor does not carry it: the house may still use this energy.
PEAK_SALE_MARGIN_KWH     = 1.2
# v2.19: a day whose solar forecast is under this fills the battery overnight
# (CliveS, 06-Nov-2026). Under about 10 kWh the sun cannot fill it, so nothing
# bought is pushed out to the grid, and every kWh bought at the cheap rate either
# runs the house or reaches the peak sale.
DULL_DAY_FILL_PV_KWH     = 10.0
COVER_LEAD_MINUTES       = 60        # finish an event-cover charge this long before its deadline (the VPP pre-charge starts 30 min before an event)
SIM_STEP_MINUTES         = 30
SEARCH_TOLERANCE_KWH     = 1e-6      # the binary search's own convergence error
MAX_HORIZON_HOURS        = 36        # bounds every simulation


class FluxDeferred(Exception):
    """Internal: an input cannot support this decision. Never escapes plan()."""


# ================================================================
# Strict numeric validation
# ================================================================

def _num(value, name, low=None, high=None):
    """A finite real number, or raise. Bools are NOT numbers here.

    `isinstance(True, int)` is True in Python, so a bool reaching a power or a
    percentage would be silently read as 1 or 0.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FluxDeferred(f"{name} is not a number")
    v = float(value)
    if not math.isfinite(v):
        raise FluxDeferred(f"{name} is not a finite number")
    if low is not None and v < low:
        raise FluxDeferred(f"{name} is below {low}")
    if high is not None and v > high:
        raise FluxDeferred(f"{name} is above {high}")
    return v


def _age(value, name, limit):
    """A non-negative age in seconds, within `limit`, or raise.

    A negative age means the timestamp is in the future — a clock step or a
    fabricated stamp. Either way it is not evidence of freshness.
    """
    v = _num(value, name)
    if v < 0:
        raise FluxDeferred(f"{name} is in the future")
    if v > limit:
        raise FluxDeferred(f"{name.replace(' age', '')} is stale")
    return v


def _aware(value, name):
    if not isinstance(value, datetime) or value.tzinfo is None \
            or value.utcoffset() is None:
        raise FluxDeferred(f"{name} is not an aware datetime")
    return value.astimezone(timezone.utc)


# ================================================================
# Inputs
# ================================================================

@dataclass(frozen=True)
class RateSpan:
    start: datetime
    end:   datetime
    p:     float


@dataclass(frozen=True)
class EventCommitment:
    """Energy this house has already promised somebody else.

    `energy_kwh` is GRID-SIDE energy for an export commitment (what the meter
    must show), or grid-side import for a free-import window.

    ACCOUNTING, precisely. One exported kWh is counted ONCE as physical energy —
    which is why overlapping commitments are combined by taking the largest, not
    by adding. The MONEY is a separate question: that same kWh can earn the
    ordinary Flux export rate from the supplier AND an event payment from the
    scheme that called for it, and both are real. What must never happen is
    counting the kWh twice, or counting either payment twice. So the reward is
    carried here for reporting and is never added to `bands.export_peak_p`, which
    is what decides whether a DISCRETIONARY trade is worth doing — a trade the
    event would have paid for anyway is not made more profitable by the event.
    """
    source:           str              # "axle" | "octopus" | ...
    kind:             str              # "export" | "import"
    start:            datetime
    end:              datetime
    energy_kwh:       float
    announced_at:     Optional[datetime] = None
    reward_p_per_kwh: Optional[float]    = None
    event_id:         str                = ""

    def overlap_kwh(self, a, b):
        """Commitment energy falling inside [a, b), pro-rated by time."""
        a = a.astimezone(timezone.utc)
        b = b.astimezone(timezone.utc)
        if self.end <= self.start or b <= a:
            return 0.0
        overlap = (min(b, self.end) - max(a, self.start)).total_seconds()
        if overlap <= 0:
            return 0.0
        total = (self.end - self.start).total_seconds()
        return self.energy_kwh * overlap / total

    def key(self):
        """Identity for change detection — a late announcement must re-plan."""
        return (self.source, self.kind, self.event_id,
                self.start.isoformat(), self.end.isoformat(),
                round(float(self.energy_kwh), 3))


@dataclass(frozen=True)
class FluxBands:
    import_cheap_p: float
    import_day_p:   float
    import_peak_p:  float
    export_cheap_p: float
    export_day_p:   float
    export_peak_p:  float
    covers_until:   datetime


@dataclass(frozen=True)
class FluxSite:
    capacity_kwh:          float
    charge_power_w:        int
    discharge_power_w:     int
    export_limit_w:        int
    import_limit_w:        int
    import_limit_verified: bool
    efficiency:            float = 0.94   # ROUND TRIP
    wear_p_per_kwh:        float = DEFAULT_WEAR_P_PER_KWH
    reserve_pct:           float = DEFAULT_RESERVE_PCT
    policy_floor_pct:      float = 0.0
    max_charge_soc_pct:    float = 100.0

    @property
    def one_way_efficiency(self):
        """Charge and discharge each, whose product is the configured round trip."""
        return math.sqrt(self.efficiency)


@dataclass(frozen=True)
class FluxFlows:
    """Live power, for site headroom. Watts, inverter sign conventions."""
    pv_w:         float
    house_w:      float
    grid_w:       float      # positive = importing
    battery_w:    float = 0.0


@dataclass(frozen=True)
class FluxInputs:
    now:              datetime
    local_tz:         object
    bands:            Optional[FluxBands]
    site:             FluxSite
    soc_pct:          Optional[float]
    house:            Optional["HalfHourProfile"]
    pv:               Optional["HourlyPvForecast"]
    flows:            Optional[FluxFlows]  = None
    commitments:      Tuple[EventCommitment, ...] = field(default_factory=tuple)
    tariff_verified:  bool = False
    commissioned:     bool = False
    enabled:          bool = False
    rates_age_s:      Optional[float] = None
    forecast_age_s:   Optional[float] = None
    telemetry_age_s:  Optional[float] = None
    flows_age_s:      Optional[float] = None
    profile_age_s:    Optional[float] = None
    # v2.3: True once the manager has bought from the grid at the DAY rate today.
    # That energy is never sold in the peak — see the peak window in plan().
    day_rate_import_today: bool = False
    # v2.6: (start, end) windows the peak sale serves FIRST (joined Saving Sessions).
    # Not a reservation: they only decide WHEN inside the peak the spare is sold.
    sale_priority:    Tuple[Tuple[datetime, datetime], ...] = field(default_factory=tuple)
    # v2.10: why derive_bands refused, in words (bands_problem), when bands is None.
    bands_problem:    str = ""
    # v2.11 (5.133.0): a Met Office or MeteoAlarm warning stands. Inside the cheap
    # window the charge then fills to the ceiling rather than to the planned need.
    storm_fill:       bool = False
    # v2.21: when the peak sale last stopped for being too small (the caller keeps it
    # from a decision with sale_tail set). Inside the same peak, MIN_RESTART_KWH applies.
    sale_paused_at:   Optional[datetime] = None


@dataclass(frozen=True)
class FluxDecision:
    mode:                  str
    owns:                  bool
    reason:                str
    decision_at:           Optional[datetime] = None
    ems_mode:              Optional[int]      = None
    charge_limit_w:        int                = 0
    discharge_limit_w:     int                = 0
    charge_cutoff_pct:     float              = 100.0
    discharge_cutoff_pct:  float              = DEFAULT_RESERVE_PCT
    decision_until:        Optional[datetime] = None
    protect_soc_pct:       float              = DEFAULT_RESERVE_PCT
    household_floor_pct:   float              = DEFAULT_RESERVE_PCT
    planned_kwh:           float              = 0.0
    margin_p:              float              = 0.0
    committed_kwh:         float              = 0.0
    infeasible_kwh:        float              = 0.0
    # v2.10: battery-side kWh the 50% minimum still needs that the time left and the
    # charge rate cannot deliver before 05:00. A configured target is not an achieved one.
    minimum_shortfall_kwh: float              = 0.0
    # v2.21: the peak sale is allowed but what is spare is under the bar to sell, so
    # the caller records the time and passes it back as FluxInputs.sale_paused_at.
    sale_tail:             bool               = False

    @property
    def deferred(self):
        return self.mode == MODE_DEFER

    def control_key(self):
        return (self.mode, self.ems_mode, self.charge_limit_w, self.discharge_limit_w,
                round(self.charge_cutoff_pct, 1), round(self.discharge_cutoff_pct, 1))


# ================================================================
# Local-time helpers — UTC arithmetic, local indexing
# ================================================================

def _wall(tz, day, hhmm):
    """Local wall time `hhmm` on local date `day`, returned IN UTC.

    UTC, not the local zone, and that is the whole point. Subtracting two aware
    datetimes that share a tzinfo makes Python ignore the zone entirely, so on a
    clock-change day `local_midnight_tomorrow - local_midnight_today` returns 24
    hours when the real answer is 23 or 25. Every boundary here is normalised to
    UTC at birth, so no arithmetic downstream can make that mistake.

    A skipped wall time is stepped forward an hour. The round trip has to go
    THROUGH UTC to detect one: `aware.astimezone(same_zone)` is a no-op and
    reports a time that does not exist as though it did.
    """
    naive = datetime(day.year, day.month, day.day, hhmm.hour, hhmm.minute)
    local = _attach(tz, naive)
    if local.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None) != naive:
        local = _attach(tz, naive + timedelta(hours=1))
    return local.astimezone(timezone.utc)


def _attach(tz, naive):
    """Attach `tz` to a naive local time, correctly for zoneinfo AND pytz.

    `naive.replace(tzinfo=pytz_zone)` yields that zone's LMT — for London that is
    a minute out, every time, for ever. pytz needs `localize`; zoneinfo must not
    be given one. Both reach this plugin: london_time prefers zoneinfo and falls
    back to pytz.
    """
    localize = getattr(tz, "localize", None)
    if callable(localize):
        return localize(naive, is_dst=True)
    return naive.replace(tzinfo=tz)


def _local_date(now, tz):
    return now.astimezone(tz).date()


def next_local(now, tz, hhmm):
    """The next instant of local wall time `hhmm` strictly after `now`."""
    day = _local_date(now, tz)
    for offset in (0, 1, 2):
        candidate = _wall(tz, day + timedelta(days=offset), hhmm)   # already UTC
        if candidate > now:
            return candidate
    raise FluxDeferred("could not resolve the next window boundary")


def in_window(now, tz, start, end):
    hhmm = now.astimezone(tz).time()
    return (start <= hhmm < end) if start < end else (hhmm >= start or hhmm < end)


def next_cheap_start(now, tz):
    return next_local(now, tz, FLUX_CHEAP_START)


def next_boundary(now, tz):
    return min(next_local(now, tz, h) for h in
               (FLUX_CHEAP_START, FLUX_CHEAP_END, FLUX_PEAK_START, FLUX_PEAK_END))


# ================================================================
# Energy series — walk UTC, index local
# ================================================================

def _profile_slots(slots, scale, what):
    raw = list(slots or [])
    if len(raw) != 48:
        raise ValueError(f"{what} must have 48 slots, got {len(raw)}")
    out = []
    for i, s in enumerate(raw):
        if isinstance(s, bool) or not isinstance(s, (int, float)) \
                or not math.isfinite(float(s)) or float(s) < 0:
            raise ValueError(f"{what} slot {i} is not a usable kWh value")
        out.append(float(s) * float(scale))
    if sum(out) <= 0.0:
        raise ValueError(f"{what} is empty")
    return tuple(out)


@dataclass(frozen=True)
class RoutineLoad:
    """A household habit the learned curves cannot be trusted to carry. v2.20.

    `weekday` is a Python weekday (Mon=0 .. Sun=6); `start` and `end` are local
    wall times on the half hour, start before end, on the same day; `kwh` is the
    energy the habit adds on top of an ordinary day across the whole span.
    """
    weekday: int
    start:   time
    end:     time
    kwh:     float
    name:    str = ""

    @property
    def hours(self):
        return ((self.end.hour * 60 + self.end.minute)
                - (self.start.hour * 60 + self.start.minute)) / 60.0

    def usable(self):
        """True when every field is something the profile can apply."""
        try:
            return (0 <= int(self.weekday) <= 6
                    and self.start.minute in (0, 30) and self.end.minute in (0, 30)
                    and self.start.second == 0 and self.end.second == 0
                    and self.hours > 0
                    and isinstance(self.kwh, (int, float)) and not isinstance(self.kwh, bool)
                    and math.isfinite(float(self.kwh)) and float(self.kwh) > 0)
        except (TypeError, ValueError, AttributeError):
            return False

    def covers(self, local):
        """True when the LOCAL instant `local` falls inside this habit."""
        return (local.weekday() == int(self.weekday)
                and self.start <= local.time().replace(tzinfo=None) < self.end)


_SPAN_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*(?:-|to)\s*(\d{1,2})[:.](\d{2})\s*$",
                      re.IGNORECASE)


def routine_from_settings(weekday, span_text, kwh_text, name=""):
    """A RoutineLoad from two settings fields, None when switched off. v2.20.

    `span_text` is "HH:MM-HH:MM" in local time ("09:00-12:00", "13:30 to 16:00"),
    on the half hour, start before end; blank switches the habit off. `kwh_text`
    is the extra energy across the span; blank or 0 also switches it off. Anything
    else raises ValueError with a sentence saying what is wrong.
    """
    span = str(span_text if span_text is not None else "").strip()
    if not span:
        return None
    raw = str(kwh_text if kwh_text is not None else "").strip()
    if not raw:
        return None
    try:
        kwh = float(raw)
    except ValueError:
        raise ValueError(f"the energy '{raw}' is not a number of kWh") from None
    if not math.isfinite(kwh) or kwh < 0 or kwh > 30:
        raise ValueError(f"the energy '{raw}' should be between 0 and 30 kWh")
    if kwh == 0:
        return None
    m = _SPAN_RE.match(span)
    if not m:
        raise ValueError(f"the hours '{span}' should look like 09:00-12:00")
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    if not (0 <= h1 <= 23 and 0 <= h2 <= 23 and m1 in (0, 30) and m2 in (0, 30)):
        raise ValueError(f"the hours '{span}' must start and end on the hour or "
                         f"half hour, within the day")
    start, end = time(h1, m1), time(h2, m2)
    if end <= start:
        raise ValueError(f"the hours '{span}' must end after they start, on the same day")
    habit = RoutineLoad(weekday=int(weekday), start=start, end=end, kwh=kwh, name=name)
    if not habit.usable():
        raise ValueError(f"the hours '{span}' cannot be used")
    return habit


class HalfHourProfile:
    """48 half-hourly kWh figures, indexed by LOCAL half-hour.

    `day_slots` (5.118.0 Sunday, 5.119.0 any weekday) maps a Python weekday
    (Mon=0 .. Sun=6) to its own 48, used for any instant that falls on that
    local weekday: a Saturday's wash and cooking land in the late morning, a
    Sunday's roast in the afternoon, where the blended curve spreads both through
    the day. Chosen per instant, so a walk from Friday night into Saturday changes
    curve at midnight. Left out, every day uses `slots`, exactly as before.

    `routine` (v2.20) is a sequence of RoutineLoad. Inside one, a half-hour is
    planned at no less than the blended curve plus the habit's own rate. A floor,
    not an addition: where the learned day curve already carries the habit, it
    stands. Unusable entries are dropped, as a bad day curve is.
    """

    def __init__(self, slots, tz, scale=1.0, day_slots=None, routine=None):
        if tz is None:
            raise ValueError("a local timezone is required")
        self.slots = _profile_slots(slots, scale, "consumption profile")
        # A day curve that is unusable is dropped rather than refused: the
        # blended curve is a complete answer on its own, and one bad day figure
        # must not take the whole planner down with it.
        self.day_slots = {}
        for weekday, day in (day_slots or {}).items():
            try:
                wd = int(weekday)
                if 0 <= wd <= 6:
                    self.day_slots[wd] = _profile_slots(day, scale, f"weekday {wd} profile")
            except (TypeError, ValueError):
                continue
        self.routine = tuple(r for r in (routine or ())
                             if isinstance(r, RoutineLoad) and r.usable())
        self.tz = tz

    def _rate_kwh_per_hour(self, instant):
        local = instant.astimezone(self.tz)
        idx   = (local.hour * 2) + (1 if local.minute >= 30 else 0)
        slots = self.day_slots.get(local.weekday(), self.slots)
        rate  = slots[idx] * 2.0          # a half-hour figure is kWh per half hour
        for habit in self.routine:
            if habit.covers(local):
                rate = max(rate, self.slots[idx] * 2.0 + float(habit.kwh) / habit.hours)
        return rate

    def _next_edge(self, instant):
        """Next real half-hour; UK local boundaries align with UTC half-hours."""
        utc = instant.astimezone(timezone.utc)
        return utc.replace(minute=(utc.minute // 30) * 30, second=0,
                           microsecond=0) + timedelta(minutes=30)

    def kwh_between(self, a, b):
        """Integrate in UTC, stepping on REAL local slot boundaries.

        The boundaries matter as much as the UTC walk. Stepping a fixed thirty
        minutes from `a` charges the whole of 15:55-16:25 at the 15:30 slot's
        rate, so a window that straddles a boundary is priced entirely from the
        wrong side of it. Walking edge to edge charges each part at its own slot.

        Walking UTC is what makes a clock change safe: the 25-hour day integrates
        25 hours and the 23-hour day 23, because nothing here does local
        arithmetic.
        """
        a = a.astimezone(timezone.utc)
        b = b.astimezone(timezone.utc)
        if b <= a:
            return 0.0
        total  = 0.0
        cursor = a
        while cursor < b:
            end   = min(self._next_edge(cursor), b)
            hours = (end - cursor).total_seconds() / 3600.0
            total += self._rate_kwh_per_hour(cursor) * hours
            cursor = end
        return total


class HourlyPvForecast:
    """Bias-corrected PV from hourly buckets keyed by LOCAL wall time."""

    def __init__(self, buckets: Mapping[str, float], tz, bias=1.0, bias_by_date=None):
        """`bias_by_date` maps a local `date` to that day's own correction factor.

        The forecast publishes a SEPARATE factor for today and tomorrow, and they
        differ — the day in progress has measured generation behind it and the
        next one has none. Applying today's factor to tomorrow's buckets biases
        the overnight charge by whatever the two days disagree by. `bias` stays
        as the fallback for any date not named.
        """
        if tz is None:
            raise ValueError("a local timezone is required")
        self.tz   = tz
        b = float(bias if bias not in (None, 0) else 1.0)
        if not math.isfinite(b) or b <= 0:
            raise ValueError("solar bias factor is not usable")
        self.bias = b
        self.bias_by_date = {}
        for day, factor in (bias_by_date or {}).items():
            try:
                value = float(factor)
            except (TypeError, ValueError):
                continue
            # 2.15: zero is a real answer. The Axle cover passes today's measured
            # tracking with no lower limit, and on a day with no PV at all (snow,
            # isolator off) that is 0. Dropping it fell back to `bias` (about 1.0),
            # so the darkest day was planned as a full-sun one. Only negative or
            # non-finite factors fall back.
            if math.isfinite(value) and value >= 0:
                self.bias_by_date[day] = value
        parsed = {}
        for key, wh in (buckets or {}).items():
            try:
                start = datetime.strptime(str(key), "%Y-%m-%d %H:%M:%S")
                value = float(wh)
            except (TypeError, ValueError):
                continue
            if isinstance(wh, bool) or not math.isfinite(value) or value < 0:
                continue
            parsed[(start.date(), start.hour)] = value
        self.buckets = parsed

    def scaled(self, factor):
        """The same forecast with every hour multiplied by `factor` (v2.2).

        For asking "what if the day is sunnier than forecast" without inventing a
        second forecast. The per-day corrections are kept and scaled with it.
        """
        f = float(factor)
        if not math.isfinite(f) or f <= 0:
            raise ValueError("a forecast can only be scaled by a positive number")
        out = HourlyPvForecast({}, self.tz, bias=self.bias * f,
                               bias_by_date={d: v * f for d, v in self.bias_by_date.items()})
        out.buckets = dict(self.buckets)
        return out

    def _bucket(self, instant):
        local = instant.astimezone(self.tz)
        return self.buckets.get((local.date(), local.hour))

    def _bias_for(self, instant):
        return self.bias_by_date.get(instant.astimezone(self.tz).date(), self.bias)

    def _next_edge(self, instant):
        """Next real hour, including each occurrence of the UK repeated hour."""
        utc = instant.astimezone(timezone.utc)
        return utc.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    def kwh_between(self, a, b):
        """Integrate on REAL local hour boundaries — see HalfHourProfile."""
        a = a.astimezone(timezone.utc)
        b = b.astimezone(timezone.utc)
        if b <= a or not self.buckets:
            return 0.0
        total  = 0.0
        cursor = a
        while cursor < b:
            end = min(self._next_edge(cursor), b)
            wh  = self._bucket(cursor)
            if wh:
                hours  = (end - cursor).total_seconds() / 3600.0
                # The day's OWN factor, applied per step — a window that spans
                # midnight covers two days with two different corrections.
                total += wh * hours / 1000.0 * self._bias_for(cursor)
            cursor = end
        return total

    def covers(self, a, b, step_minutes=SIM_STEP_MINUTES):
        """True only when every step in [a, b) has a published bucket.

        A missing hour is NOT zero sun. Zero is the safe reading when the answer
        decides what to protect and the expensive one when it decides what to buy,
        so the caller asks explicitly and the planner defers when the answer would
        be load-bearing.
        """
        a = a.astimezone(timezone.utc)
        b = b.astimezone(timezone.utc)
        if b <= a:
            return True
        step   = timedelta(minutes=step_minutes)
        cursor = a
        while cursor < b:
            if self._bucket(cursor) is None:
                return False
            cursor += step
        return True


# ================================================================
# Band derivation — contiguous, single-priced, account-paired
# ================================================================

def _covered_until(spans, start):
    """How far a set of spans covers contiguously from `start`, with no conflicts.

    Returns None on a gap at `start` or on overlapping spans that disagree on
    price — a disagreement means two products (an October change, say) and
    averaging across them would invent a price nobody published.
    """
    ordered = sorted(spans, key=lambda s: s.start)
    cursor  = start
    for span in ordered:
        if span.end <= cursor:
            continue
        if span.start > cursor:
            return cursor if cursor > start else None
        if span.start < cursor:
            overlapping = [o for o in ordered
                           if o.start < span.end and o.end > span.start]
            if len({round(float(o.p), 4) for o in overlapping}) > 1:
                return None
        cursor = span.end
    return cursor if cursor > start else None


def _band_price(spans, tz, band_start, band_end, day):
    """The single published price of one band on one local day, or None.

    One day, never a mean across days: Flux re-versions, and the average of an
    old product and a new one is a price that was never charged.
    """
    values = set()
    for span in spans:
        local = span.start.astimezone(tz)
        if local.date() != day:
            continue
        hhmm = local.time()
        inside = (band_start <= hhmm < band_end if band_start < band_end
                  else (hhmm >= band_start or hhmm < band_end))
        if inside:
            values.add(round(float(span.p), 4))
    if len(values) != 1:
        return None
    return values.pop()


def _day_price(spans, tz, day):
    values = set()
    for span in spans:
        local = span.start.astimezone(tz)
        if local.date() != day:
            continue
        hhmm = local.time()
        if FLUX_CHEAP_START <= hhmm < FLUX_CHEAP_END:
            continue
        if FLUX_PEAK_START <= hhmm < FLUX_PEAK_END:
            continue
        values.add(round(float(span.p), 4))
    if len(values) != 1:
        return None
    return values.pop()


def _band_window(spans, tz, day, pick_cheapest):
    """(start, end) local times of the cheapest/dearest band on one day."""
    priced = {}
    for span in spans:
        if span.end <= span.start:
            continue
        s = span.start.astimezone(tz)
        if s.date() != day:
            continue
        e = span.end.astimezone(tz)
        priced.setdefault(round(float(span.p), 4), set()).add(
            (s.strftime("%H:%M"), e.strftime("%H:%M")))
    if not 3 <= len(priced) <= 4:
        return None
    windows = priced[min(priced) if pick_cheapest else max(priced)]
    if len(windows) != 1:
        return None
    start_s, end_s = windows.pop()
    if start_s == end_s:
        return None
    return (time(int(start_s[:2]), int(start_s[3:])),
            time(int(end_s[:2]), int(end_s[3:])))


def derive_bands(import_spans, export_spans, tz, now, day=None):
    """Six prices for ONE local day plus how far the published rates reach.

    Refuses — returns None — unless all of this holds:
      * both sides cover contiguously from `now`, with no gaps and no
        conflicting overlapping prices;
      * each band on the chosen day has ONE published price (no averaging);
      * the cheapest import band and the dearest export band sit on the clock
        both this module and the executor pin.
    """
    if not import_spans or not export_spans or tz is None:
        return None
    now = _aware(now, "now")
    imp_until = _covered_until(import_spans, now)
    exp_until = _covered_until(export_spans, now)
    if imp_until is None or exp_until is None:
        return None

    day = day or _local_date(now, tz)
    if _band_window(import_spans, tz, day, True) != (FLUX_CHEAP_START, FLUX_CHEAP_END):
        return None
    if _band_window(export_spans, tz, day, False) != (FLUX_PEAK_START, FLUX_PEAK_END):
        return None

    prices = {
        "import_cheap_p": _band_price(import_spans, tz, FLUX_CHEAP_START, FLUX_CHEAP_END, day),
        "import_peak_p":  _band_price(import_spans, tz, FLUX_PEAK_START, FLUX_PEAK_END, day),
        "import_day_p":   _day_price(import_spans, tz, day),
        "export_cheap_p": _band_price(export_spans, tz, FLUX_CHEAP_START, FLUX_CHEAP_END, day),
        "export_peak_p":  _band_price(export_spans, tz, FLUX_PEAK_START, FLUX_PEAK_END, day),
        "export_day_p":   _day_price(export_spans, tz, day),
    }
    if any(v is None for v in prices.values()):
        return None
    return FluxBands(covers_until=min(imp_until, exp_until), **prices)


def bands_problem(import_spans, export_spans, tz, now, day=None):
    """Why derive_bands refuses, in words; "" when it does not (v2.10).

    Says which side and from when, because the fix differs: a side Octopus has not
    published yet (1-Oct-2026: no October export price) is waited out, a band shape
    that is not Flux any more is a tariff change. Never a price, never a guess.
    """
    if tz is None:
        return "the local timezone is unavailable"
    now = _aware(now, "now")

    def _side(spans, name):
        if not spans:
            return f"Octopus has published no Flux {name} prices at all"
        until = _covered_until(spans, now)
        if until is None:
            last = max(s.end for s in spans).astimezone(tz)
            if last <= now:
                return (f"Octopus has not published the Flux {name} prices beyond "
                        f"{last:%H:%M} on {last.day} {last:%B}, so there is no {name} "
                        f"price for now")
            return (f"the published Flux {name} prices have a gap or two different "
                    f"prices for the same time")
        return ""

    for spans, name in ((import_spans, "import"), (export_spans, "export")):
        why = _side(spans, name)
        if why:
            return why
    day = day or _local_date(now, tz)
    if _band_window(import_spans, tz, day, True) != (FLUX_CHEAP_START, FLUX_CHEAP_END):
        return (f"today's published import prices do not have the Flux cheap band at "
                f"{FLUX_CHEAP_START:%H:%M} to {FLUX_CHEAP_END:%H:%M}")
    if _band_window(export_spans, tz, day, False) != (FLUX_PEAK_START, FLUX_PEAK_END):
        return (f"today's published export prices do not have the Flux peak band at "
                f"{FLUX_PEAK_START:%H:%M} to {FLUX_PEAK_END:%H:%M}")
    if derive_bands(import_spans, export_spans, tz, now, day) is None:
        return "one of today's Flux bands has more than one published price"
    return ""


def _free_hour_booked(commitments, window_end, tz):
    """True when a booked free-import window falls in the day this cheap window
    serves (v2.10: the one test, shared by the planner and the manager's fallback)."""
    free_kwh = _commitment_kwh(commitments, window_end,
                               next_local(window_end, tz, FLUX_CHEAP_START), "import")
    return free_kwh >= MIN_TRADE_KWH


def cheap_window_minimum_pct(site, commitments, now, tz):
    """The agreed overnight minimum in force NOW, or 0.0 (v2.10).

    CHARGE_MIN_PCT, capped by the site's charge ceiling, while the 02:00-04:58 charging window
    is open; 0.0 outside it and on a day with a booked free hour, which wants the
    room. ONE owner: the planner's _minimum_charge and the manager's fallback both
    read this, so the rule cannot hold in one and lapse in the other (1-Oct-2026).
    """
    if tz is None or not in_window(now, tz, FLUX_CHEAP_START, FLUX_CHARGE_END):
        return 0.0
    window_end = next_local(now, tz, FLUX_CHARGE_END)
    if _free_hour_booked(commitments, window_end, tz):
        return 0.0
    return max(0.0, min(CHARGE_MIN_PCT, float(site.max_charge_soc_pct)))


# ================================================================
# The chronological energy budget
# ================================================================

def carry_forward_spans(spans, tz, until):
    """(spans, carried_from): `spans` extended to reach `until` by repeating the last
    published local day, or the spans unchanged and None (v2.9.1).

    The last day is the 24 local hours before the schedule ends. Each repeat moves it
    one local day on, so the bands stay on the wall clock across a clock change.
    `carried_from` is where the published schedule stopped, for the caller to report.
    Nothing is carried when the schedule already reaches `until`, when it is empty, or
    when it does not hold a whole day to repeat.
    """
    if not spans or tz is None or until is None:
        return list(spans or []), None
    ordered = sorted(spans, key=lambda x: x.start)
    last = max(x.end for x in ordered)
    if last >= until:
        return list(ordered), None

    def _day_on(when, days=1):
        local = when.astimezone(tz).replace(tzinfo=None) + timedelta(days=days)
        return _attach(tz, local).astimezone(timezone.utc)

    day_start = _day_on(last, -1)
    if min(x.start for x in ordered) > day_start:
        return list(ordered), None
    template = []
    for x in ordered:
        a, b = max(x.start, day_start), min(x.end, last)
        if b > a:
            template.append((a, b, x.p))
    out, k = list(ordered), 1
    while max(x.end for x in out) < until and k <= 14:
        for a, b, price in template:
            out.append(RateSpan(start=_day_on(a, k), end=_day_on(b, k), p=price))
        k += 1
    return out, last


def commitment_energy_kwh(commitments, a, b, kind="export"):
    """Public alias — the ONE overlap budget. Callers outside this module must
    use it rather than summing, or two schemes paying for the same exported kWh
    get reserved twice."""
    return _commitment_kwh(commitments, a, b, kind=kind)


def _commitment_kwh(commitments, a, b, kind="export"):
    """Physical energy the meter must show over [a, b), NOT a sum of rewards.

    Two schemes can pay for the SAME exported kWh — an Axle dispatch that happens
    to coincide with an Octopus session earns both, and the house still exports
    once. Summing them would reserve twice the energy and sell none of it. So
    overlapping commitments are combined by taking the largest demand in each
    slice, and only genuinely separate windows add up.
    """
    a = a.astimezone(timezone.utc)
    b = b.astimezone(timezone.utc)
    relevant = [c for c in commitments if c.kind == kind and c.end > a and c.start < b]
    if not relevant:
        return 0.0
    edges = sorted({a, b} | {c.start for c in relevant if a < c.start < b}
                   | {c.end for c in relevant if a < c.end < b})
    total = 0.0
    for start, end in zip(edges, edges[1:]):
        total += max(c.overlap_kwh(start, end) for c in relevant)
    return total


@dataclass(frozen=True)
class SimInputs:
    """The four things a walk reads, for a caller that is not making a decision.

    `build_steps`, `simulate` and `required_start_kwh` only ever touch these
    four attributes of a FluxInputs. The Weekend Happy Hour booking check
    (v5.112.0) simulates a Sunday that has not happened yet, with no live
    telemetry, rates or ages behind it, so it passes this instead of inventing
    the rest of a FluxInputs.
    """
    site:        FluxSite
    house:       "HalfHourProfile"
    pv:          "HourlyPvForecast"
    commitments: Tuple[EventCommitment, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class WalkResult:
    """Everything one forward walk learns.

    `run_steps` returns the first four as a tuple, in the order every older
    caller unpacks. The last two were added for free-import windows (v5.112.0):
    how much free grid energy the battery actually took, and how much surplus
    sunshine found no room — the second is what a free hour pushes out when it
    lands on a day the roof would have filled anyway.
    """
    end_kwh:     float
    min_kwh:     float
    unmet_kwh:   float
    max_kwh:     float
    spill_kwh:   float = 0.0
    free_in_kwh: float = 0.0
    # v2.20: house load (after the sun) a free-import window served from the grid.
    free_house_kwh: float = 0.0


def build_steps(inputs, a, b):
    """The half-hourly demand/supply grid for [a, b), built ONCE.

    Separated from the walk because `required_start_kwh` binary-searches over it:
    rebuilding the series forty times meant forty passes over the profile and the
    forecast, and the supervisor runs this on the plugin's only thread every ten
    seconds. Built once, the search is forty cheap numeric loops.

    Each step is (start, hours, house kWh, PV kWh, export commitment kWh, free
    import kWh). The last is GRID-SIDE energy a booked free-import window may
    bring in during the step (v5.112.0) — before it existed, a Happy Hour was
    handed to the planner as a commitment and then never read, so the overnight
    charge filled the battery that the free hour needed empty.
    """
    a       = a.astimezone(timezone.utc)
    b       = b.astimezone(timezone.utc)
    steps   = []
    step    = timedelta(minutes=SIM_STEP_MINUTES)
    cursor  = a
    horizon = min(b, a + timedelta(hours=MAX_HORIZON_HOURS))
    while cursor < horizon:
        end = min(cursor + step, horizon)
        steps.append((
            cursor,
            (end - cursor).total_seconds() / 3600.0,
            inputs.house.kwh_between(cursor, end),
            inputs.pv.kwh_between(cursor, end),
            _commitment_kwh(inputs.commitments, cursor, end, "export"),
            _commitment_kwh(inputs.commitments, cursor, end, "import"),
        ))
        cursor = end
    return steps


def walk(site, steps, start_kwh, serve_house=True, no_charge_until=None):
    """Walk a prebuilt grid and return a WalkResult.

    Per step, in this order:
      1. PV serves the house directly — that energy never touches the battery,
         which is why gross solar is not a headroom figure;
      2. surplus PV serves any export commitment;
      3. the battery covers the rest of the commitment, at the discharge
         efficiency and within the discharge power limit;
      4. the battery covers the remaining house load, if `serve_house` — except
         inside a free-import window, where the grid serves it for nothing;
      5. whatever PV is still spare charges the battery, at the charge efficiency
         and within the charge power limit, up to capacity. Anything left over is
         SPILL: sunshine with nowhere to go but the grid;
      6. inside a free-import window, the grid then fills whatever charge rate
         and room the sun left, up to the window's budget.

    Both power limits bind per step. Without them a 12 kW hour of sun banks 12
    kWh through a 1 kW charger, and the plan rests on energy the inverter could
    never have moved. The sun goes first in step 6 because it is free as well and
    would otherwise be spilled; the charge limit is one limit shared by both.

    A free window never counts in a step that also carries an export commitment.
    The manager FAILS CLOSED when a turn-down and a Happy Hour are live together,
    so a plan that banked the free energy anyway would rest on an import the
    manager is going to refuse.

    `no_charge_until` models the regime an EXPORT decision creates: in mode 5 the
    charge limit is zero, so surplus PV goes to the grid, not the battery. A
    floor worked out assuming that PV would be banked, and then acted on by a
    decision that prevents the banking, invalidates its own premise. PV sent to
    the grid on purpose like that is not counted as spill.

    Commitment shortfall is reported, never absorbed.
    """
    eff      = site.one_way_efficiency
    capacity = site.capacity_kwh
    energy   = max(0.0, min(float(start_kwh), capacity))
    low = high = energy
    unmet    = 0.0
    spill    = 0.0
    free_in  = 0.0
    free_house = 0.0
    for cursor, hours, house, pv, event, free in steps:
        max_in  = site.charge_power_w / 1000.0 * hours
        max_out = site.discharge_power_w / 1000.0 * hours

        direct    = min(pv, house)
        surplus   = pv - direct
        house_rem = house - direct
        out_left  = max_out

        from_pv   = min(surplus, event)
        surplus  -= from_pv
        event_rem = event - from_pv
        if event_rem > 0:
            need = event_rem / eff
            take = min(need, energy, out_left)
            energy   -= take
            out_left -= take
            if take < need - 1e-9:
                unmet += (need - take) * eff

        free_step = free > 0 and event <= 0
        if free_step:
            free_house += max(0.0, house_rem)
            house_rem = 0.0           # the grid serves the house, for nothing

        if serve_house and house_rem > 0:
            need = house_rem / eff
            take = min(need, energy, out_left)
            energy   -= take
            out_left -= take

        # Review 02-10-2026: a step that STRADDLES no_charge_until banks only its
        # share after it. The whole step used to count as no-charge, so the peak
        # export floor rose by up to half an hour of sunshine (about 0.9 kWh on a
        # June evening) as `now` moved through each half-hour and fell back at the
        # next, which alone was enough to start and stop the sale. The unbanked
        # share goes to the grid on purpose and is not spill. Steps wholly on one
        # side are unchanged.
        if no_charge_until is None or cursor >= no_charge_until:
            frac = 1.0
        else:
            after = (cursor + timedelta(hours=hours) - no_charge_until).total_seconds()
            frac = max(0.0, min(1.0, after / 3600.0 / hours)) if hours > 0 else 0.0
        if frac > 0:
            surplus *= frac
            max_in  *= frac
            if surplus > 0:
                # Same arithmetic as before free windows existed, written so the
                # part that did not fit can be counted: min(capacity, e + x*eff).
                wanted  = min(surplus, max_in)
                room_in = max(0.0, capacity - energy) / eff
                if wanted >= room_in:
                    pv_in, energy = room_in, capacity
                else:
                    pv_in, energy = wanted, energy + wanted * eff
                spill += surplus - pv_in
            else:
                pv_in = 0.0
            if free_step and energy < capacity:
                grid_in = min(free, max(0.0, max_in - pv_in),
                              max(0.0, capacity - energy) / eff)
                if grid_in > 0:
                    energy   = min(capacity, energy + grid_in * eff)
                    free_in += grid_in

        low  = min(low, energy)
        high = max(high, energy)
    return WalkResult(end_kwh=energy, min_kwh=low, unmet_kwh=unmet, max_kwh=high,
                      spill_kwh=spill, free_in_kwh=free_in, free_house_kwh=free_house)


def run_steps(site, steps, start_kwh, serve_house=True, no_charge_until=None):
    """Walk a prebuilt grid. Returns (end_kwh, min_kwh, unmet_kwh, max_kwh).

    The tuple form every planning caller unpacks; `walk` is the same walk with
    the spill and free-import totals as well. See `walk` for the order of play.
    """
    r = walk(site, steps, start_kwh, serve_house=serve_house,
             no_charge_until=no_charge_until)
    return r.end_kwh, r.min_kwh, r.unmet_kwh, r.max_kwh


def simulate(inputs, start_kwh, a, b, serve_house=True, no_charge_until=None):
    """Convenience wrapper: build the grid and walk it once."""
    return run_steps(inputs.site, build_steps(inputs, a, b), start_kwh,
                     serve_house=serve_house, no_charge_until=no_charge_until)


def required_start_kwh(inputs, a, b, floor_kwh, no_charge_until=None):
    """Least battery energy at `a` that keeps the low-water mark at `floor_kwh`
    and meets every commitment in [a, b).

    Binary search over a forward walk. A search rather than a closed form because
    the two efficiencies, the two power limits, the capacity ceiling and PV
    arriving mid-horizon all interact; forty numeric passes over a prebuilt grid
    costs nothing, and the walk is the thing being tested.

    Returns (required_kwh, infeasible_kwh) — infeasible when even a full battery
    cannot do it, which is reported, never rounded away.
    """
    capacity = inputs.site.capacity_kwh
    steps    = build_steps(inputs, a, b)

    def ok(start):
        _end, low, unmet, _high = run_steps(inputs.site, steps, start,
                                            no_charge_until=no_charge_until)
        return (low >= floor_kwh - SEARCH_TOLERANCE_KWH
                and unmet <= SEARCH_TOLERANCE_KWH)

    if ok(floor_kwh):
        lo, hi = 0.0, floor_kwh
    elif not ok(capacity):
        _end, low, unmet, _high = run_steps(inputs.site, steps, capacity,
                                            no_charge_until=no_charge_until)
        return capacity, max(0.0, (floor_kwh - low)) + unmet
    else:
        lo, hi = floor_kwh, capacity
    for _ in range(40):
        mid = (lo + hi) / 2.0
        if ok(mid):
            hi = mid
        else:
            lo = mid
    # `ok` accepts within a tolerance, so the converged answer sits a hair BELOW
    # the true requirement. Give it back, rounded the safe way: a requirement
    # under-reported by a millionth of a kWh is what turns an exact 80% target
    # into 79% once it is floored to a whole percent.
    return min(capacity, hi + SEARCH_TOLERANCE_KWH), 0.0


def _pct(kwh, capacity):
    return max(0.0, min(100.0, kwh / capacity * 100.0)) if capacity > 0 else 0.0


# ================================================================
# Floors
# ================================================================

def _reserve_floor_pct(site):
    """The flat reserve, raised by policy. Never rounded down."""
    return min(100.0, float(math.ceil(max(float(site.reserve_pct),
                                          float(site.policy_floor_pct)))))


def reserve_floor_pct(site):
    """Public alias, for the Weekend Happy Hour booking check (v5.112.0). One
    reserve rule — a caller outside the planner must not write its own."""
    return _reserve_floor_pct(site)


def local_wall(tz, day, hhmm):
    """Public alias of `_wall`: local wall time on a local date, returned in UTC,
    safe across a clock change. For callers outside the planner (v5.112.0)."""
    return _wall(tz, day, hhmm)


def household_floor_pct(inputs, until):
    """The floor the HOUSE may not eat into: reserve plus event commitments.

    Separate from the export floor on purpose. A house holding its reserve plus
    exactly its evening demand must be allowed to consume that demand — a single
    floor that protected all future household consumption from the household
    itself would leave the battery full and the house importing at the day rate,
    which is precisely backwards.
    """
    site  = inputs.site
    floor = _reserve_floor_pct(site)
    committed = _commitment_kwh(inputs.commitments, inputs.now, until, "export")
    if committed <= 0:
        return floor
    # The battery has to hold the promised grid-side energy plus its losses.
    need = committed / site.one_way_efficiency
    return min(100.0, float(math.ceil(floor + _pct(need, site.capacity_kwh))))


def _sale_floor_kwh(site):
    """The low-water mark at 2am a discretionary sale must leave (v2.18).

    The reserve plus PEAK_SALE_MARGIN_KWH. Shared by the sell floor and the
    resale sizing, so the night charge buys for the same stop level the sale
    keeps rather than for one it no longer sells down to.
    """
    reserve = site.capacity_kwh * _reserve_floor_pct(site) / 100.0
    return min(site.capacity_kwh, reserve + PEAK_SALE_MARGIN_KWH)


def export_floor_pct(inputs, until, no_charge_until=None):
    """The floor DISCRETIONARY export may not sell through.

    Everything the house is forecast to need between now and `until`, plus every
    committed kWh, plus the reserve and PEAK_SALE_MARGIN_KWH — worked out chronologically, so a sunny
    tomorrow afternoon cannot pay for tonight, and worked out under the regime
    the export itself creates (see `no_charge_until`).
    """
    site      = inputs.site
    floor_kwh = _sale_floor_kwh(site)
    need_kwh, _infeasible = required_start_kwh(inputs, inputs.now, until, floor_kwh,
                                               no_charge_until=no_charge_until)
    return min(100.0, float(math.ceil(_pct(need_kwh, site.capacity_kwh))))


# ================================================================
# Prices
# ================================================================

def _export_is_profitable(bands, site):
    """(worth doing, margin p/kWh) for storing a cheap kWh and selling it at peak.

    One-way efficiencies: a kWh delivered to the grid cost cheap_p / (eff * eff)
    to put there, which is the configured round trip, plus wear.
    """
    cost_p   = (bands.import_cheap_p / (site.one_way_efficiency ** 2)) + site.wear_p_per_kwh
    margin_p = bands.export_peak_p - cost_p
    return margin_p >= MIN_ARBITRAGE_MARGIN_P, round(margin_p, 3)


# ================================================================
# Physical headroom
# ================================================================

def import_headroom_w(inputs):
    """Spare site import capacity: the limit less what the house is already drawing.

    The inverter rating is not spare supply capacity. Requires fresh flows —
    without them the headroom is unknown, and an unknown headroom defers.
    """
    site = inputs.site
    if inputs.flows is None:
        raise FluxDeferred("the live power readings needed to size a grid charge "
                           "are not available")
    _age(inputs.flows_age_s, "the power readings age", MAX_FLOW_AGE_S)
    house_net_w = max(0.0, _num(inputs.flows.house_w, "house power")
                      - max(0.0, _num(inputs.flows.pv_w, "PV power")))
    return max(0, int(site.import_limit_w - house_net_w))


def export_headroom_w(inputs):
    """Spare battery discharge before the grid export cap is reached.

    Grid export is battery discharge plus PV less house load, so the PV already
    flowing counts against the cap.
    """
    site = inputs.site
    if inputs.flows is None:
        raise FluxDeferred("the live power readings needed to size an export are "
                           "not available")
    _age(inputs.flows_age_s, "the power readings age", MAX_FLOW_AGE_S)
    pv_surplus_w = max(0.0, _num(inputs.flows.pv_w, "PV power")
                       - _num(inputs.flows.house_w, "house power"))
    return max(0, int(site.export_limit_w - pv_surplus_w))


# ================================================================
# Gates
# ================================================================

def _validate(inputs):
    """Raises FluxDeferred with a plain reason for anything unusable."""
    site = inputs.site
    if not inputs.enabled:
        raise FluxDeferred("the Flux strategy is switched off")
    if not inputs.commissioned:
        raise FluxDeferred("commissioning has not been signed off - the physical "
                           "limits and the hand-back behaviour have not been proven "
                           "on this inverter")
    if not inputs.tariff_verified:
        raise FluxDeferred("the account has not been verified as Flux on BOTH the "
                           "import and the export agreement (a tariff override is a "
                           "rehearsal, not proof)")
    _aware(inputs.now, "now")
    if inputs.local_tz is None:
        raise FluxDeferred("the local timezone is unavailable")
    if inputs.bands is None:
        raise FluxDeferred(inputs.bands_problem
                           or "the published Flux import and export rates could not be "
                              "read as a contiguous Flux shape")
    _age(inputs.rates_age_s, "the Flux rates age", MAX_RATES_AGE_S)
    if inputs.bands.covers_until <= inputs.now:
        raise FluxDeferred("the published Flux rates do not reach the present moment")
    if inputs.soc_pct is None:
        raise FluxDeferred("the battery state of charge is unknown")
    _num(inputs.soc_pct, "the battery state of charge", 0.0, 100.0)
    _age(inputs.telemetry_age_s, "the inverter reading age", MAX_TELEMETRY_AGE_S)
    if inputs.house is None:
        raise FluxDeferred("the household consumption profile is not available")
    _age(inputs.profile_age_s, "the consumption profile age", MAX_PROFILE_AGE_S)
    if inputs.pv is None:
        raise FluxDeferred("the solar forecast is not available")
    _age(inputs.forecast_age_s, "the solar forecast age", MAX_FORECAST_AGE_S)
    if not site.import_limit_verified:
        raise FluxDeferred("the site import limit has not been verified, so a grid "
                           "charge cannot be sized safely")
    _num(site.capacity_kwh, "the battery capacity", 0.1)
    _num(site.charge_power_w, "the charge power limit", 1)
    _num(site.discharge_power_w, "the discharge power limit", 1)
    _num(site.import_limit_w, "the site import limit", 1)
    _num(site.export_limit_w, "the site export limit", 0)
    _num(site.efficiency, "the battery efficiency", 0.01, 1.0)
    _num(site.wear_p_per_kwh, "the battery wear cost", 0.0)
    _num(site.reserve_pct, "the battery reserve", 0.0, 100.0)
    _num(site.policy_floor_pct, "the policy floor", 0.0, 100.0)
    _num(site.max_charge_soc_pct, "the maximum charge SOC", 1.0, 100.0)
    for c in inputs.commitments:
        _aware(c.start, f"the {c.source} commitment start")
        _aware(c.end, f"the {c.source} commitment end")
        _num(c.energy_kwh, f"the {c.source} commitment energy", 0.0)
        if c.end <= c.start:
            raise FluxDeferred(f"the {c.source} commitment ends before it starts")


def _decision_until(inputs, hard_end=None):
    """Soonest of: our lease, the next band edge, the price coverage, any window
    end, and the next commitment edge — a commitment starting is a re-plan."""
    ends = [inputs.now + timedelta(minutes=MAX_DECISION_MINUTES),
            next_boundary(inputs.now, inputs.local_tz),
            inputs.bands.covers_until]
    if hard_end is not None:
        ends.append(hard_end)
    for c in inputs.commitments:
        for edge in (c.start, c.end):
            if edge > inputs.now:
                ends.append(edge)
    return min(ends)


# ================================================================
# The window plans
# ================================================================

def _charge_plan(inputs, fill=False):
    """(target_pct, power_w, buy_kwh, margin_p, household_kwh, infeasible_kwh, buffer_kwh,
    late_kwh).

    `fill` (v2.19) buys to the ceiling whatever the day needs, as a warning does; the
    caller decides when (dull_day_fill).

    `buffer_kwh` is the part of CHARGE_MARGIN_KWH this charge makes room for. The sum
    is the same either side of it: the house, then the peak sale, then the buffer.
    `late_kwh` is the part of `infeasible_kwh` that the battery has room for but the
    time left in the window cannot deliver (v2.17); the rest will not fit at all.
    """
    site   = inputs.site
    tz     = inputs.local_tz
    bands  = inputs.bands
    eff    = site.one_way_efficiency
    # 5.134.0: a normal night stores NIGHTLY_CHARGE_PCT; a warning stores the full ceiling.
    # An announced export commitment (an Axle event) is energy the battery owes, so it
    # keeps the full ceiling: capping it lower would quietly under-deliver the event.
    owes_export = any(c.kind == "export" for c in inputs.commitments)
    cap_pct = (float(site.max_charge_soc_pct) if (inputs.storm_fill or owes_export)
               else min(float(site.max_charge_soc_pct), NIGHTLY_CHARGE_PCT))

    window_end  = next_local(inputs.now, tz, FLUX_CHARGE_END)
    horizon_end = next_local(window_end, tz, FLUX_CHEAP_START)

    # A charge buys on the strength of a forecast, so it must have one — for the
    # rest of the cheap window as well as the day it is buying for.
    if not inputs.pv.covers(inputs.now, horizon_end):
        raise FluxDeferred("the solar forecast does not cover the day ahead, so a "
                           "grid charge cannot be sized against it")

    floor_pct = _reserve_floor_pct(site)
    floor_kwh = site.capacity_kwh * floor_pct / 100.0
    have_kwh  = site.capacity_kwh * float(inputs.soc_pct) / 100.0

    # What must be in the battery by the END of the window. The house draws
    # during 02:00-05:00 too, so the requirement is worked from the window end
    # and the cheap-window load is added back below.
    need_at_end, infeasible = required_start_kwh(inputs, window_end, horizon_end, floor_kwh)

    # The house's own draw during the cheap window is served by the GRID, not by
    # the battery: mode 3 is Charge Grid First, and the target's discharge limit
    # is zero. So it is not bought into the battery — buying it twice would
    # overstate the charge by a whole window's consumption. It does compete for
    # site import capacity, and that is handled where it belongs, in the power
    # calculation below.
    household_target_kwh = min(need_at_end, site.capacity_kwh * cap_pct / 100.0)
    household_buy_kwh    = max(0.0, household_target_kwh - have_kwh)

    # Headroom: only the NET surplus the sun is expected to put INTO the battery
    # is worth leaving room for. It can never push the target below what the
    # house and the commitments need. A booked free-import hour is in the walk
    # too (v5.112.0), so the room it will fill is left empty rather than bought.
    ceiling_kwh = site.capacity_kwh * cap_pct / 100.0
    _end, _low, _unmet, peak_kwh = simulate(inputs, household_target_kwh,
                                            window_end, horizon_end)
    solar_gain_kwh = max(0.0, peak_kwh - household_target_kwh)
    headroom_ceiling = max(household_target_kwh,
                           min(ceiling_kwh, site.capacity_kwh - solar_gain_kwh))

    profitable, margin_p = _export_is_profitable(bands, site)
    room_kwh = 0.0
    if profitable:
        room_kwh = min(max(0.0, headroom_ceiling - household_target_kwh),
                       _resale_room_kwh(inputs, household_target_kwh, window_end,
                                        horizon_end, ceiling_kwh))
    # v2.16: the buffer takes only the room the sale left, and only what a brighter
    # day would not push back out, so a sunny day still has space for its own sun.
    sized_kwh  = household_target_kwh + room_kwh
    buffer_kwh = _sun_room_kwh(
        inputs, sized_kwh, min(CHARGE_MARGIN_KWH, max(0.0, headroom_ceiling - sized_kwh)),
        window_end, next_local(window_end, tz, FLUX_PEAK_START))
    arb_kwh = max(0.0, sized_kwh + buffer_kwh - max(have_kwh, household_target_kwh))

    buy_kwh = household_buy_kwh + arb_kwh
    # Review 02-10-2026: MIN_TRADE_KWH was also the STOP test, so every night the
    # charge stopped about 0.5 kWh (1.5%) short of its own target. The planner has
    # no record of its last decision, but it does not need one here: inside
    # 02:00-05:00 both decisions pin discharge to zero, so the battery can only
    # rise and nothing can restart a finished charge. The charge now runs until
    # the SOC reaches the whole-percent cutoff. The cost is that a battery opening
    # the window within 0.5 kWh of its target also tops up that last bit, once.
    # A warning fills the battery to the ceiling in this window, whatever the day
    # needs (CliveS, 24-Oct-2026: battery health is not the priority). A booked
    # free-import hour's room is not kept back in that case.
    if inputs.storm_fill or fill:
        buy_kwh = max(buy_kwh, ceiling_kwh - have_kwh)
    if buy_kwh <= 0:
        return None, 0, 0.0, margin_p, household_buy_kwh, infeasible, buffer_kwh, 0.0

    # The charge cutoff is a ceiling on SOC, so it is the target the battery
    # should reach — never above the configured maximum charge SOC, arbitrage
    # included.
    target_kwh = min(ceiling_kwh, have_kwh + buy_kwh)
    # The epsilon is not cosmetic: the requirement comes from a binary search
    # that converges to within a tolerance, so an exact 80% lands at 79.9999
    # about half the time, and flooring that gives away a whole percent.
    target_pct = min(cap_pct,
                     float(math.floor(_pct(target_kwh, site.capacity_kwh) + 1e-3)))
    # Done once the SOC is at the cutoff (the same 0.05% slack _minimum_charge
    # uses, so a reading of 83.96% against an 84% cutoff is not a new charge).
    if target_pct <= float(inputs.soc_pct) + 0.05:
        return None, 0, 0.0, margin_p, household_buy_kwh, infeasible, buffer_kwh, 0.0

    hours_left = max(1.0 / 60.0, (window_end - inputs.now).total_seconds() / 3600.0)
    # max(1, ...): a tail of a few Wh must not round to 0 W and read as "no
    # spare import capacity" (review 02-10-2026).
    wanted_w   = max(1, int((buy_kwh / eff / hours_left) * 1000.0))
    available  = min(site.charge_power_w, import_headroom_w(inputs))
    power_w    = max(0, min(wanted_w, available))
    if power_w <= 0:
        raise FluxDeferred("the site has no spare import capacity for a grid charge "
                           "right now")
    # What the window can no longer physically deliver. A charge sized correctly
    # and started too late is still short, and the shortfall is a fact the log
    # should carry rather than something the target quietly rounds away.
    deliverable = available / 1000.0 * hours_left * eff
    late_kwh    = max(0.0, buy_kwh - deliverable)
    infeasible += late_kwh
    return (target_pct, power_w, buy_kwh, margin_p, household_buy_kwh, infeasible,
            buffer_kwh, late_kwh)


# v2.10: the shortest time left the minimum's power is sized on. Below a minute the
# sum asks for absurd power that the charge rate caps anyway; the floor only keeps the
# division finite, it is not a planning horizon (v2.9 used 15 minutes, see header).
MIN_HOURS_LEFT = 1.0 / 60.0


def day_pv_kwh(inputs, window_end):
    """The solar forecast for the day this cheap window serves, in kWh (v2.19).

    From the end of the window to the next 02:00, as published (bias-corrected),
    not the CHARGE_PV_FACTOR-scaled forecast the charge is sized on.
    """
    return inputs.pv.kwh_between(window_end,
                                 next_local(window_end, inputs.local_tz, FLUX_CHEAP_START))


def dull_day_fill(inputs, window_end):
    """True when the 02:00-05:00 charge should fill the battery (v2.19).

    The day is forecast under DULL_DAY_FILL_PV_KWH and no free-import hour is booked
    (that one needs empty battery, so its room is kept). A warning fills anyway
    through storm_fill.
    """
    if inputs.storm_fill:
        return False
    if _free_hour_booked(inputs.commitments, window_end, inputs.local_tz):
        return False
    return day_pv_kwh(inputs, window_end) < DULL_DAY_FILL_PV_KWH


def _minimum_charge(inputs, window_end, target_pct, power_w, buy_kwh, minimum):
    """(target_pct, power_w, buy_kwh, raised_kwh, shortfall_kwh) with the nightly
    minimum applied (v2.9; v2.10 sizes on the real time left and reports a shortfall).

    `minimum` comes from cheap_window_minimum_pct, 0.0 on a free-hour day. `target_pct`
    None means the plan found nothing to buy. It never lowers a target, never exceeds
    the site's charge ceiling, and sizes the power to reach the minimum by the end of
    the window, within the site's charge rate and spare import capacity. `raised_kwh` is
    what it added (battery side); `shortfall_kwh` is the part of the minimum the time
    left cannot deliver at that power, 0.0 when it is reachable.
    """
    site = inputs.site
    soc = float(inputs.soc_pct)
    if minimum <= 0 or soc >= minimum - 0.05:
        return target_pct, power_w, buy_kwh, 0.0, 0.0
    need_kwh = (minimum - soc) / 100.0 * site.capacity_kwh          # battery side
    hours_left = max(MIN_HOURS_LEFT, (window_end - inputs.now).total_seconds() / 3600.0)
    wanted_w = int(math.ceil(need_kwh / site.one_way_efficiency / hours_left * 1000.0))
    available = min(site.charge_power_w, import_headroom_w(inputs))
    power = int(min(max(int(power_w or 0), wanted_w), available))
    reachable_kwh = max(0, power) / 1000.0 * hours_left * site.one_way_efficiency
    shortfall = max(0.0, need_kwh - reachable_kwh)
    if shortfall < 0.01:
        shortfall = 0.0
    shortfall = round(shortfall, 2)
    if target_pct is not None and float(target_pct) >= minimum:
        # v2.10.1: a plan already aiming above the minimum still has to be able to
        # REACH it. The power rises to what the minimum needs if the plan asked for
        # less, and whatever the time left cannot deliver is reported, not hidden.
        return target_pct, max(int(power_w or 0), power), buy_kwh, 0.0, shortfall
    if power <= 0:
        return target_pct, power_w, buy_kwh, 0.0, round(need_kwh, 2)
    total = max(float(buy_kwh or 0.0), need_kwh)
    return (minimum, power, total, max(0.0, total - float(buy_kwh or 0.0)),
            round(shortfall, 2))


def _resale_room_kwh(inputs, base_kwh, window_end, horizon_end, ceiling_kwh):
    """Battery kWh above `base_kwh` worth buying at 02:00-05:00 to sell 4pm-7pm (v2.2).

    Two limits, and the smaller wins:

      * THE PEAK CAN ONLY SELL SO MUCH. Export is capped, so three hours sell a
        fixed amount. Whatever the sun leaves in the battery at 4pm above what the
        house needs until the next cheap window is sold first, and a purchase can
        only add the rest. Worked on the forecast, like the household charge.
      * THE SUN MUST NOT PUSH IT BACK OUT. The day is re-walked with the forecast
        raised by RESALE_PV_OPTIMISM, and the purchase is limited to what that
        brighter day would still find room for before 4pm: bought energy that
        makes the sun spill, or crowds out a free Happy Hour, is energy bought at
        the cheap rate and sold at the day rate, or not needed at all.
    """
    site     = inputs.site
    eff      = site.one_way_efficiency
    tz       = inputs.local_tz
    peak_at  = next_local(window_end, tz, FLUX_PEAK_START)
    peak_end = next_local(peak_at, tz, FLUX_PEAK_END)
    top      = max(0.0, ceiling_kwh - base_kwh)
    if top <= 0 or peak_at >= horizon_end:
        return 0.0

    # 1. What the peak can still sell, battery side.
    peak_hours  = (peak_end - peak_at).total_seconds() / 3600.0
    sellable    = min(site.discharge_power_w, site.export_limit_w) / 1000.0 * peak_hours
    at_peak, _low, _unmet, _high = simulate(inputs, base_kwh, window_end, peak_at)
    floor_kwh   = _sale_floor_kwh(site)
    keep, _inf  = required_start_kwh(inputs, peak_at, horizon_end, floor_kwh,
                                     no_charge_until=peak_end)
    solar_spare = max(0.0, at_peak - keep)
    by_peak     = max(0.0, sellable / eff - solar_spare)
    if by_peak <= 0:
        return 0.0

    # 2. What a sunnier day would not push out before the peak.
    return _sun_room_kwh(inputs, base_kwh, min(top, by_peak), window_end, peak_at)


def _sun_room_kwh(inputs, base_kwh, want_kwh, window_end, peak_at):
    """How much of `want_kwh` above `base_kwh` a brighter day leaves in the battery.

    The day to the peak is re-walked with the forecast raised by RESALE_PV_OPTIMISM.
    Energy that would make that day spill, or crowd out a free Happy Hour, is bought
    at the cheap rate and pushed out at the day rate, so it is not worth buying.
    """
    site = inputs.site
    if want_kwh <= 0:
        return 0.0
    scale = getattr(inputs.pv, "scaled", None)
    if scale is None:
        return want_kwh
    bright = SimInputs(site=site, house=inputs.house, pv=scale(RESALE_PV_OPTIMISM),
                       commitments=inputs.commitments)
    steps  = build_steps(bright, window_end, peak_at)

    def displaced(extra):
        r = walk(site, steps, base_kwh + extra)
        return r.spill_kwh - r.free_in_kwh

    base = displaced(0.0)
    hi   = want_kwh
    if displaced(hi) - base <= RESALE_SPILL_TOLERANCE:
        return hi
    lo = 0.0
    for _ in range(30):
        mid = (lo + hi) / 2.0
        if displaced(mid) - base <= RESALE_SPILL_TOLERANCE:
            lo = mid
        else:
            hi = mid
    return lo


@dataclass(frozen=True)
class EventCover:
    """An Axle event the battery cannot cover on its own (v2.5).

    `active` is True once it is time to buy; before that the cover is only
    planned, so the forecast has every chance to make it unnecessary.
    """
    active:       bool
    buy_kwh:      float           # grid-side
    target_pct:   float           # SOC to charge to, now
    start_by:     datetime        # latest start that still finishes in time
    deadline:     datetime        # event start, or 4pm when the event is in the peak
    event_start:  datetime
    needed_kwh:   float           # battery kWh wanted at the deadline
    arriving_kwh: float           # battery kWh the deadline would see without it
    reason:       str


def event_cover(inputs, source="axle", avoid_peak=True):
    """The import an upcoming `source` export event needs, or None (v2.5).

    The battery must reach the deadline holding every commitment still to come
    and the house's need until the next 02:00, above the reserve: the same walk
    the peak export floor uses. The deadline is the first upcoming event's start,
    or the 4pm peak when the event falls inside it and `avoid_peak` (so the
    energy is bought at the day rate, not the peak rate). An event already
    running is the VPP driver's business, not this function's.

    Pure, and it never raises for missing inputs: no forecast, no profile or no
    reading means no cover, and the house simply runs from the battery.
    """
    site = inputs.site
    tz   = inputs.local_tz
    now  = inputs.now
    if inputs.house is None or inputs.pv is None or inputs.soc_pct is None:
        return None
    try:
        until = next_cheap_start(now, tz)
    except FluxDeferred:
        return None
    upcoming = sorted((c for c in inputs.commitments
                       if c.kind == "export" and c.source == source
                       and now < c.start < until),
                      key=lambda c: c.start)
    if not upcoming:
        return None
    event_start = upcoming[0].start
    deadline    = event_start
    need_until  = until
    in_peak     = False
    if avoid_peak:
        # Review 02-10-2026: the peak on the EVENT's own local day. next_local(now)
        # rolled to tomorrow's 4pm once 16:00 had passed, so a 5pm event stopped
        # counting as "in the peak" and the cover bought the whole evening at the
        # peak price.
        ev_day     = event_start.astimezone(tz).date()
        peak_start = _wall(tz, ev_day, FLUX_PEAK_START)
        peak_end   = _wall(tz, ev_day, FLUX_PEAK_END)
        if peak_start <= event_start < peak_end:
            if now < peak_start:
                deadline = peak_start
            else:
                # Already inside the peak: buy only for the event itself (its
                # energy and the house during it, above the reserve and margin).
                # The evening after 7pm is cheaper imported at the day rate when it
                # comes, and anything else inside the peak costs the same peak price
                # straight from the grid, without the battery's losses.
                in_peak    = True
                need_until = max(c.end for c in upcoming if c.start == event_start)
    try:
        floor_kwh = site.capacity_kwh * _reserve_floor_pct(site) / 100.0
        needed, _infeasible = required_start_kwh(
            inputs, deadline, need_until,
            min(site.capacity_kwh, floor_kwh + COVER_MARGIN_KWH))
        now_kwh = float(inputs.soc_pct) / 100.0 * site.capacity_kwh
        arriving, _low, _unmet, _high = simulate(inputs, now_kwh, now, deadline)
    except (FluxDeferred, TypeError, ValueError, ArithmeticError):
        return None
    short = needed - arriving
    if short < MIN_TRADE_KWH:
        return None
    eff        = site.one_way_efficiency
    buy_kwh    = short / eff
    charge_kw  = max(0.1, min(site.charge_power_w, site.import_limit_w) / 1000.0)
    start_by   = deadline - timedelta(hours=buy_kwh / charge_kw,
                                      minutes=COVER_LEAD_MINUTES)
    target_pct = min(float(site.max_charge_soc_pct),
                     float(math.ceil(_pct(now_kwh + short, site.capacity_kwh))))
    active     = now >= start_by
    when       = deadline.astimezone(tz).strftime("%H:%M")
    who        = ("on its own needs" if in_peak else "and the house until 2am need")
    reason     = (f"the Axle event at {event_start.astimezone(tz):%H:%M} {who} "
                  f"about {_pct(needed, site.capacity_kwh):.0f}% by "
                  f"{when}, and running the house the battery would have about "
                  f"{_pct(arriving, site.capacity_kwh):.0f}%, so about "
                  f"{buy_kwh:.1f} kWh is bought from the grid")
    return EventCover(active=active, buy_kwh=round(buy_kwh, 2),
                      target_pct=target_pct, start_by=start_by, deadline=deadline,
                      event_start=event_start, needed_kwh=round(needed, 2),
                      arriving_kwh=round(arriving, 2), reason=reason)


def _sale_priority_holdback(inputs, window_end):
    """(grid kWh to keep for later priority windows, first such start) (v2.6).

    Only windows that start after now and inside this peak count; a window that
    is running is being served. Each takes what the export limit sells in its
    part of the peak, less what the roof sends out through the same limit then
    and less any export commitment already covering it (v2.8).
    """
    site = inputs.site
    cap_kw = min(site.discharge_power_w, site.export_limit_w) / 1000.0
    hold, first = 0.0, None
    for start, end in sorted(inputs.sale_priority or ()):
        try:
            start = _aware(start, "a sale priority start").astimezone(timezone.utc)
            end = _aware(end, "a sale priority end").astimezone(timezone.utc)
        except FluxDeferred:
            continue
        a, b = max(start, inputs.now), min(end, window_end)
        if start <= inputs.now or b <= a:
            continue
        hours = (b - a).total_seconds() / 3600.0
        roof = max(0.0, inputs.pv.kwh_between(a, b) - inputs.house.kwh_between(a, b))
        # v2.8: an export commitment over the same hour (an Axle event) already
        # has its energy out of the sale and exports the same kWh once, so the
        # window needs nothing more.
        promised = _commitment_kwh(inputs.commitments, a, b, "export")
        hold += max(0.0, cap_kw * hours - roof - promised)
        first = start if first is None else min(first, start)
    return hold, first


def _export_plan(inputs):
    """(floor_pct, power_w, surplus_kwh, committed_kwh).

    The floor is computed with charging suppressed until the end of the peak
    window, because that is exactly what exporting does: mode 5 pins the charge
    limit at zero, so any PV surplus during the window reaches the grid and not
    the battery. Working the floor out as though that PV were being banked, and
    then preventing the banking, is how a plan comes to need energy it has just
    given away.
    """
    site   = inputs.site
    until  = next_cheap_start(inputs.now, inputs.local_tz)
    peak_end = next_local(inputs.now, inputs.local_tz, FLUX_PEAK_END)
    floor  = export_floor_pct(inputs, until, no_charge_until=peak_end)
    surplus_kwh = max(0.0, (float(inputs.soc_pct) - floor) / 100.0
                      * site.capacity_kwh) * site.one_way_efficiency
    # FULL battery power, and let the inverter's own grid export cap (40038) hold
    # the meter at the DNO limit. Sizing the limit to "cap less live PV" (5.109.x)
    # moved the target every tick as PV moved, and read ZERO whenever the roof
    # alone filled the cap — which the plan took as "nothing worth selling" and
    # handed back, flapping mode 5 / mode 2 through the first live peak
    # (17-Sep-2026, 16:43-16:46). The cap is hardware-enforced in Remote EMS
    # discharge: the 11-Sep Axle event drove 4.7 kW from the battery and the grid
    # export peaked at 4.05 kW. The energy is still bounded by the sell floor.
    # The headroom call stays for its freshness check on the live readings.
    export_headroom_w(inputs)
    power_w = max(0, int(site.discharge_power_w)) if site.export_limit_w > 0 else 0
    committed = _commitment_kwh(inputs.commitments, inputs.now, until, "export")
    return floor, power_w, surplus_kwh, committed


# ================================================================
# plan()
# ================================================================

def plan(inputs):
    """Inputs in, one decision out. Pure. `owns` False means release.

    EVERY DECISION LEAVES WITH A BAND THE EXECUTOR ACCEPTS (review 02-10-2026):
    the floor never above the ceiling. A cheap-window charge whose target sat
    below the household floor (the roof covers an Axle event the floor counts in
    full) asked for exactly that. The executor refused it every tick as "Invalid
    target energy band", the manager stood aside for Flux, and nothing charged
    all night. With the floor brought down to the ceiling the battery is still
    never asked to go below what it is being filled to.
    """
    decision = _plan(inputs)
    top, bottom = decision.charge_cutoff_pct, decision.discharge_cutoff_pct
    if top is not None and bottom is not None and bottom > top:
        decision = replace(decision, discharge_cutoff_pct=top)
    return decision


def _plan(inputs):
    """The decision itself; plan() makes its band safe."""
    try:
        floor_guess = _reserve_floor_pct(inputs.site)
    except (TypeError, ValueError, OverflowError, AttributeError):
        # The floor is reported on a defer as well, and a NaN reserve must not
        # turn a refusal into a traceback.
        floor_guess = DEFAULT_RESERVE_PCT
    try:
        _validate(inputs)
    except FluxDeferred as exc:
        return FluxDecision(mode=MODE_DEFER, owns=False, decision_at=inputs.now,
                            reason=f"no Flux decision - {exc}",
                            protect_soc_pct=floor_guess,
                            household_floor_pct=floor_guess)

    site  = inputs.site
    tz    = inputs.local_tz
    bands = inputs.bands
    floor = _reserve_floor_pct(site)

    try:
        next_cheap = next_cheap_start(inputs.now, tz)
        house_floor = household_floor_pct(inputs, next_cheap)
        committed   = _commitment_kwh(inputs.commitments, inputs.now, next_cheap, "export")

        # ── the cheap window ────────────────────────────────────────────────
        if in_window(inputs.now, tz, FLUX_CHEAP_START, FLUX_CHARGE_END):
            window_end = next_local(inputs.now, tz, FLUX_CHARGE_END)
            # v2.7: plan the charge on a dimmer day than forecast, so a forecast that
            # is too sunny no longer leaves the peak sale or the evening short.
            sized_inputs = replace(inputs, pv=inputs.pv.scaled(CHARGE_PV_FACTOR))
            # v2.19: a dull day fills the battery. What the fill adds over the sized
            # charge is worked out so the reason can say which kWh are for what.
            fill = dull_day_fill(inputs, window_end)
            (target_pct, power_w, buy_kwh, margin_p,
             household_kwh, infeasible, buffer_kwh, late_kwh) = _charge_plan(
                 sized_inputs, fill=fill)
            fill_kwh = 0.0
            if fill and target_pct is not None:
                sized = _charge_plan(sized_inputs)
                fill_kwh = max(0.0, buy_kwh - (sized[2] if sized[0] is not None else 0.0))
            # Say so when a booked free hour shaped the charge. An armed state has
            # to be visible BEFORE it fires, or the first anyone learns of a
            # smaller overnight charge is a battery that looks under-filled.
            free_note = ""
            free_kwh = _commitment_kwh(
                inputs.commitments, window_end,
                next_local(window_end, tz, FLUX_CHEAP_START), "import")
            if free_kwh >= MIN_TRADE_KWH:
                free_note = (f", leaving room for up to {free_kwh:.0f} kWh of free "
                             f"Happy Hour electricity later in the day")
            # v2.9: at least CHARGE_MIN_PCT by the end of the window, except on a
            # day with a booked free hour.
            min_note = ""
            minimum = cheap_window_minimum_pct(site, inputs.commitments, inputs.now, tz)
            (target_pct, power_w, buy_kwh, raised_kwh,
             shortfall_kwh) = _minimum_charge(
                inputs, window_end, target_pct, power_w, buy_kwh, minimum)
            if raised_kwh > 0:
                min_note = (f", and {raised_kwh:.1f} kWh of that is to bring the "
                            f"battery up to the {minimum:.0f}% minimum")
            if shortfall_kwh > 0:
                min_note += (f". The time left and the charge rate fall about "
                             f"{shortfall_kwh:.1f} kWh short of the {minimum:.0f}% "
                             f"minimum by {FLUX_CHARGE_END:%H:%M}")
            if target_pct is None:
                return FluxDecision(
                    mode=MODE_HOLD, owns=True, decision_at=inputs.now,
                    ems_mode=EMS_SELF_CONSUMPTION,
                    charge_limit_w=int(site.charge_power_w), discharge_limit_w=0,
                    charge_cutoff_pct=float(site.max_charge_soc_pct),
                    discharge_cutoff_pct=house_floor,
                    decision_until=_decision_until(inputs, window_end),
                    protect_soc_pct=house_floor, household_floor_pct=house_floor,
                    margin_p=margin_p, committed_kwh=committed,
                    infeasible_kwh=infeasible,
                    minimum_shortfall_kwh=shortfall_kwh,
                    reason=("the cheap window is open and the battery already holds "
                            "everything the day ahead is forecast to need"
                            + min_note + free_note))
            kept_kwh = min(buffer_kwh, max(0.0, buy_kwh - household_kwh - fill_kwh))
            arb_kwh  = max(0.0, buy_kwh - household_kwh - kept_kwh - fill_kwh)
            reason  = (f"cheap window - buying about {buy_kwh:.1f} kWh at "
                       f"{bands.import_cheap_p:.1f}p to {target_pct:.0f}%, of which "
                       f"{household_kwh:.1f} kWh is what the house and its "
                       f"commitments need")
            if arb_kwh >= MIN_TRADE_KWH and raised_kwh <= 0:
                reason += (f", and {arb_kwh:.1f} kWh is for the peak window at a "
                           f"{margin_p:.1f}p margin")
            if kept_kwh >= MIN_TRADE_KWH:
                reason += f", and {kept_kwh:.1f} kWh is kept back as a margin"
            if fill_kwh >= MIN_TRADE_KWH:
                reason += (f", and {fill_kwh:.1f} kWh fills the battery because only "
                           f"about {day_pv_kwh(inputs, window_end):.0f} kWh of sun is "
                           f"forecast for the day")
            reason += min_note + free_note
            # v2.17: room the battery has but the time left cannot fill is a different
            # fact from energy that will not fit, and is said only at a trading size.
            # On 3-Nov-2026 the last minutes of the window put a 0.1 kWh "will not fit"
            # on and off the plan every tick, and each flip logged the plan again.
            no_room_kwh = infeasible - late_kwh
            if no_room_kwh >= MIN_REPORTED_KWH:
                reason += (f". About {no_room_kwh:.1f} kWh of what is needed will not "
                           f"fit in the battery, so the house will import some of it "
                           f"at the day rate")
            if late_kwh >= MIN_TRADE_KWH:
                reason += (f". About {late_kwh:.1f} kWh of it cannot be bought in the "
                           f"time left before {FLUX_CHARGE_END:%H:%M}")
            return FluxDecision(
                mode=MODE_CHARGE, owns=True, decision_at=inputs.now,
                ems_mode=EMS_CHARGE_GRID,
                charge_limit_w=int(power_w), discharge_limit_w=0,
                charge_cutoff_pct=float(target_pct), discharge_cutoff_pct=house_floor,
                decision_until=_decision_until(inputs, window_end),
                protect_soc_pct=house_floor, household_floor_pct=house_floor,
                planned_kwh=round(buy_kwh, 2), margin_p=margin_p,
                committed_kwh=committed, infeasible_kwh=infeasible,
                minimum_shortfall_kwh=shortfall_kwh, reason=reason)

        # ── the peak window ─────────────────────────────────────────────────
        if in_window(inputs.now, tz, FLUX_PEAK_START, FLUX_PEAK_END):
            window_end = next_local(inputs.now, tz, FLUX_PEAK_END)
            # An unpublished hour is not zero sun here either. Reading it as zero
            # would hide the PV that decides whether to hand back rather than
            # hold a mode that cannot charge — the case where a missing forecast
            # silently throws the afternoon's generation at the grid.
            if not inputs.pv.covers(inputs.now, window_end):
                raise FluxDeferred("the solar forecast does not cover the rest of "
                                   "the peak window, so what is spare cannot be "
                                   "worked out")
            profitable, margin_p = _export_is_profitable(bands, site)
            sell_floor, power_w, surplus_kwh, committed = _export_plan(inputs)
            # v2.3 (CliveS, 26-Sep-2026): a day that has bought at the day rate
            # does not export in the peak. What is in the battery is then partly
            # day-rate energy, and 24.4p in against 27.7p out loses money after the
            # round trip and wear. The battery runs the house through the peak
            # instead, which is what the day-rate purchase was for.
            day_rate_bought = bool(inputs.day_rate_import_today)
            # v2.6: keep what a later Saving Session in this peak can sell for it.
            hold_raw, hold_from = _sale_priority_holdback(inputs, window_end)
            hold_kwh = min(hold_raw, surplus_kwh)
            sell_now = surplus_kwh - hold_kwh
            # v2.8: "holding" is a window being waited for, whatever is spare now.
            holding = hold_raw >= MIN_TRADE_KWH
            # v2.21: a sale already stopped in this peak restarts only at the higher bar.
            paused = (inputs.sale_paused_at is not None
                      and in_window(inputs.sale_paused_at, tz, FLUX_PEAK_START,
                                    FLUX_PEAK_END)
                      and inputs.sale_paused_at <= inputs.now
                      and next_local(inputs.sale_paused_at, tz, FLUX_PEAK_END)
                      == window_end)
            sell_bar = MIN_RESTART_KWH if paused else MIN_TRADE_KWH
            if (day_rate_bought or (not profitable) or sell_now < sell_bar
                    or power_w <= 0):
                # NOT exporting means mode 2 with the charge limit at zero, and
                # that would throw away any PV the roof is still making. If the
                # sun is working, hand back instead: the existing manager runs
                # self consumption, which charges from PV AND serves the house —
                # the one thing a single-direction target cannot express.
                pv_left = inputs.pv.kwh_between(inputs.now, window_end)
                house_left = inputs.house.kwh_between(inputs.now, window_end)
                # Review 02-10-2026: a sale that is allowed and has run the spare
                # down under MIN_TRADE_KWH, but not to the floor (see below).
                tail_of_sale = (not day_rate_bought and profitable and power_w > 0
                                and sell_now > 0.0)
                why = ("the battery was topped up at the day rate today, and "
                       "selling that back at the peak price loses money after "
                       "losses and wear" if day_rate_bought else
                       "selling does not cover what it cost to store, after losses "
                       "and wear" if not profitable else
                       (f"the {hold_kwh:.1f} kWh spare is kept for the Saving Session "
                        f"at {hold_from.astimezone(tz):%H:%M}, so it sells then")
                       if holding and surplus_kwh >= MIN_TRADE_KWH else
                       (f"the {sell_now:.1f} kWh still spare is under the "
                        f"{MIN_RESTART_KWH:.1f} kWh it takes to start selling again")
                       if tail_of_sale and sell_now >= MIN_TRADE_KWH else
                       (f"the {sell_now:.1f} kWh still spare is too little to be worth "
                        f"selling") if tail_of_sale else
                       "there is nothing spare above what the house and its "
                       "commitments need before the cheap rate comes back")
                # v2.8: not while holding for a window. Handing back let the manager
                # bank the roof's surplus, which lifted the spare over the threshold
                # and started the sale again, over and over. Running the house keeps
                # the battery's charge for the window and sells the roof's surplus at
                # the peak rate.
                # Review 02-10-2026: nor when a sale is allowed and has only run the
                # spare down under MIN_TRADE_KWH. The same flip happened with no
                # session at all (104 mode changes 16:00-19:00 on a sunny replay).
                # The planner has no record of its last decision, so the hysteresis
                # is in where the roof goes: above the sell floor it is sold, not
                # banked, so the spare cannot climb back over the threshold. At or
                # below the floor (nothing spare) the roof is still banked, for the
                # evening. What is left under the threshold stays for the house.
                if (not holding and not tail_of_sale
                        and (pv_left - house_left) >= MIN_TRADE_KWH):
                    return FluxDecision(
                        mode=MODE_SOLAR, owns=False, decision_at=inputs.now,
                        protect_soc_pct=sell_floor, household_floor_pct=house_floor,
                        committed_kwh=committed, margin_p=margin_p,
                        reason=(f"peak window, but {why}, and the roof is still "
                                f"generating, so the existing manager keeps the "
                                f"inverter and banks the solar"))
                return FluxDecision(
                    mode=MODE_SUPPLY_HOUSE, owns=True, decision_at=inputs.now,
                    ems_mode=EMS_SELF_CONSUMPTION,
                    charge_limit_w=0, discharge_limit_w=int(site.discharge_power_w),
                    charge_cutoff_pct=float(site.max_charge_soc_pct),
                    discharge_cutoff_pct=house_floor,
                    decision_until=_decision_until(
                        inputs, min(window_end, hold_from) if holding else window_end),
                    protect_soc_pct=sell_floor, household_floor_pct=house_floor,
                    margin_p=margin_p, committed_kwh=committed,
                    sale_tail=tail_of_sale and not holding,
                    reason=f"peak window, but {why}, so the battery runs the house")
            if holding:
                # Sell only what the session will not want; the floor keeps the rest.
                sell_floor = min(100.0, float(math.ceil(
                    sell_floor + _pct(hold_kwh / site.one_way_efficiency,
                                      site.capacity_kwh))))
            reason = (f"peak window - about {sell_now:.1f} kWh is spare above what "
                      f"the house needs before 2am, selling at "
                      f"{bands.export_peak_p:.1f}p for a {margin_p:.1f}p margin after "
                      f"losses and wear, holding {sell_floor:.0f}% back")
            if holding:
                reason += (f", and {hold_kwh:.1f} kWh more for the Saving Session at "
                           f"{hold_from.astimezone(tz):%H:%M}")
            if committed > 0:
                reason += (f" (including {committed:.1f} kWh already promised to a "
                           f"grid event, which is paid separately and is not part of "
                           f"this sale)")
            return FluxDecision(
                mode=MODE_EXPORT, owns=True, decision_at=inputs.now,
                ems_mode=EMS_DISCHARGE_PV,
                charge_limit_w=0, discharge_limit_w=int(power_w),
                charge_cutoff_pct=float(site.max_charge_soc_pct),
                discharge_cutoff_pct=sell_floor,
                decision_until=_decision_until(
                    inputs, min(window_end, hold_from) if holding else window_end),
                protect_soc_pct=sell_floor, household_floor_pct=house_floor,
                planned_kwh=round(sell_now, 2), margin_p=margin_p,
                committed_kwh=committed, reason=reason)

        # ── everything else ─────────────────────────────────────────────────
        return FluxDecision(
            mode=MODE_SOLAR, owns=False, decision_at=inputs.now,
            protect_soc_pct=house_floor, household_floor_pct=house_floor,
            committed_kwh=committed,
            reason=OUTSIDE_WINDOWS_REASON)

    except FluxDeferred as exc:
        return FluxDecision(mode=MODE_DEFER, owns=False, decision_at=inputs.now,
                            protect_soc_pct=floor, household_floor_pct=floor,
                            reason=f"no Flux decision - {exc}")


def commitment_signature(commitments):
    """Stable identity of a commitment set, for detecting a late announcement."""
    return tuple(sorted(c.key() for c in commitments))


def describe(decision):
    if decision.deferred:
        return decision.reason
    return f"{decision.mode.replace('_', ' ')}: {decision.reason}"


# A whole number masks to ONE "#", never one per digit: "19.0" and "9.9" are
# both a kWh figure that moved, and a per-digit mask made them different keys.
# An interior "." or "," is part of the number; a full stop ending a sentence is
# not, because it is not followed by a digit.
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")


def note_spell(decision):
    """What the inverter is being asked to do, without a single figure: the mode, and
    whether it is charging or discharging. While this stays the same the notes belong to
    one spell; when it changes, something has really happened. See note_to_log()."""
    return (decision.mode, decision.ems_mode,
            decision.charge_limit_w > 0, decision.discharge_limit_w > 0)


def note_control_key(decision):
    """The part of the control state a PLAN NOTE is allowed to be keyed on.

    control_key() is the register-level identity: it exists so the executor
    re-writes the inverter when any commanded value moves, and it therefore
    carries the raw watt figures. `charge_limit_w` is re-derived on every plan
    from the energy still to buy and the time left to buy it in, so on the
    night of 18/19-Sep-2026 it wandered between 316W and 337W and changed on
    essentially every tick. It appears NOWHERE in the message.

    So keying the note on control_key() reproduced the very bug v5.110.3 set
    out to fix, one layer down: 143 plan notes between 02:00 and 05:00, at a
    metronomic 27 seconds apart, carrying five distinct sentences between them.
    The running figure had simply moved out of the prose and into the fields.

    THE KEY MUST BE AS COARSE AS THE MESSAGE. Power is not in the note at all,
    so only its SIGN is kept -- charging or not, discharging or not. The
    cutoffs are in the note as whole percentages, so they are kept as whole
    percentages: when the text says 41% and then 42%, that is a visible change
    and deserves a line; 41.4% against 41.2% is not.
    """
    # 2.10.2 (SigenEnergyManager 5.131.1): NOT the floor. In a peak sale the floor
    # is what the house needs until 2am, which falls a point every few minutes, and
    # keying on it wrote the same sentence 16 times between 16:00 and 18:00 on
    # 1-Oct-2026. CliveS: "I dont need to see these logs every minute or two". The
    # charge TARGET stays: it is the overnight plan and moves a few times a night.
    return note_spell(decision) + (round(decision.charge_cutoff_pct),)


def note_key(decision):
    """Dedupe key for the one-line [Flux] plan note: the note-level control
    fields, plus the reason with its DIGITS masked.

    `reason` carries a running figure -- "buying about 7.9 kWh", "spare above
    what the house needs", "for the peak in 12 minutes" -- which moves on
    almost every tick. A key built from the prose therefore never matched
    itself and the "never the same line twice" guard never once fired: 310
    [Flux] lines reached the Indigo event log on 18-Sep-2026, one per tick,
    103 of them between 02:00 and 05:00.

    Masking only the digits is deliberately weaker than keying on the control
    state alone. Two plans can share every control field and still say
    different things -- MODE_SUPPLY_HOUSE explains itself either as "selling
    does not cover what it cost to store" or as "there is nothing spare above
    what the house needs", with identical registers -- so a key that ignored
    the wording would swallow a genuinely different explanation. A NEW wording
    is always news; a change of only the digits is not. A wording that comes
    back is for note_to_log() to judge.

    It uses note_control_key(), NOT control_key(): see there for why the
    register-level identity is the wrong granularity for a sentence.
    """
    masked = _NUMBER_RE.sub("#", decision.reason)
    return f"{note_control_key(decision)}|{masked}"


# How long the wording of the last [Flux] note in the log may be out of date (v2.22). Its
# figures may be older. Tried on every note logged from 17-Sep to 22-Dec-2026: about 1,030
# lines at 5 minutes, 980 at 15, and hardly any fewer after that.
NOTE_STALE_S = 900.0


@dataclass(frozen=True)
class NotesSaid:
    """What note_to_log() needs to be handed back on the next tick (v2.22)."""
    spell:  tuple       # note_spell() of the notes below
    logged: frozenset   # note_key() of every note logged in this spell
    last:   str         # the one logged last
    seen:   float       # when that one was last true, in seconds


def note_to_log(decision, before, now):
    """(log this note?, the NotesSaid to hand back next time). `before` is what the last
    call returned, None before the first; `now` is a time in seconds.

    A note is logged the first time it is true. One already logged is logged again only
    when the last one logged has not been true for NOTE_STALE_S. Comparing a note only with
    the one before it wrote a line at every change when two took turns; never logging an
    earlier one again would leave the wrong one standing as the last line.

    A change in what the inverter is asked to do starts afresh, so a sale that stops,
    starts and stops again says so each time, however close together.
    """
    key, spell = note_key(decision), note_spell(decision)
    if not before or before.spell != spell:
        return True, NotesSaid(spell, frozenset((key,)), key, now)
    if key == before.last:
        return False, replace(before, seen=now)
    seen = min(before.seen, now)          # a clock put back starts the wait again
    if key in before.logged and now - seen < NOTE_STALE_S:
        return False, replace(before, seen=seen)
    return True, NotesSaid(spell, before.logged | {key}, key, now)
