#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    forward_plan.py
# Description: The plan ahead: what the battery is expected to do in each half hour
#              from now, and why. Pure functions, no network and no Indigo.
# Author:      CliveS & Claude Fable 5.2 (1.0); Claude Opus 5.6 (1.1, 1.2)
# Date:        22-12-2026 13:40
# Version:     1.2
#
# ONE PLANNER. Every half hour of the plan is decided by flux_strategy.plan(), the
# same function the supervisor acts on, given the same inputs with the clock moved
# on and the battery level the plan itself has reached. Nothing here decides
# anything: this file only carries the battery level from one decision to the next.
#
# Between decisions the energy moves as flux_strategy.walk() moves it (the sun
# serves the house, then a promised export, then the battery; the battery serves
# what the sun did not), with three things walk() leaves to its callers: the
# battery stops serving the house at the floor the decision names, what goes to
# and comes from the grid is counted, and nothing passes the site's export limit.
# tests/suite/test_forward_plan.py pins the two together.
#
# WHERE THE PLAN AND THE SUPERVISOR CAN DIFFER. The decisions are the planner's
# own, but the plan steps in half hours and the supervisor every minute, so a
# sale that ends at ten past is shown ending on the half hour; the plan assumes
# every decision reaches the inverter at once, with no stand-down and nothing
# else holding it but a power cut's four hours (see Hold; a sale that has to wait
# for those starts about five minutes after them, once the stand-down is over);
# the slots after the first read the forecast with the days
# after tomorrow added (see build()); and where Octopus has not sent the next
# prices yet the plan goes on with today's, while the supervisor waits for the
# real ones (see _prices_ahead()).
#
# WHAT THE PLAN DOES NOT KNOW (said in the plan itself, see NOT_IN_PLAN):
#   * the daytime manager's own moves outside the 2am and 4pm windows: exporting
#     ahead of a sunny afternoon, holding export back, a top-up at the day rate;
#   * events nobody has announced yet (Axle, Saving Sessions, a free hour);
#   * tomorrow's prices where they differ from today's, and a storm warning that
#     has not been issued.
# It is the plan as it stands, redone every few minutes, not a promise.

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import flux_strategy as fs
from solar_shade import sun_position

SLOT_MINUTES       = 30
DEFAULT_HOURS      = 24
MAX_HOURS          = fs.MAX_HORIZON_HOURS
FULL_PCT           = 99.0     # at or above this the battery is called full

ACTION_CHARGE = "charge"
ACTION_HOLD   = "hold"
ACTION_SELL   = "sell"
ACTION_HOUSE  = "house"
ACTION_SELF   = "self"

# What each action is called in a sentence. Internal names never reach a person.
ACTION_WORDS = {
    ACTION_CHARGE: "charging from the grid at the cheap rate",
    ACTION_HOLD:   "holding the battery while the grid runs the house at the cheap rate",
    ACTION_SELL:   "selling to the grid at the peak price",
    ACTION_HOUSE:  "running the house from the battery through the peak",
    ACTION_SELF:   "running the house on its own",
}

NOT_IN_PLAN = (
    "the daytime manager's own moves outside the 2am and 4pm windows, such as "
    "exporting ahead of a sunny afternoon or a top-up at the day rate",
    "grid events and free hours that have not been announced yet",
    "tomorrow's prices where they differ from today's",
)
# Said as well when a power cut's hold covers a charge (Plan.left_out).
MANAGERS_CHARGE = ("the everyday manager's own sum for a charge it buys while the Flux "
                   "controller stands aside, which can come to less than is shown")

_MODE_ACTION = {
    fs.MODE_CHARGE:       ACTION_CHARGE,
    fs.MODE_HOLD:         ACTION_HOLD,
    fs.MODE_EXPORT:       ACTION_SELL,
    fs.MODE_SUPPLY_HOUSE: ACTION_HOUSE,
    fs.MODE_SOLAR:        ACTION_SELF,
}


@dataclass(frozen=True)
class Slot:
    start:         datetime
    end:           datetime
    action:        str
    reason:        str
    soc_start_pct: float
    soc_end_pct:   float
    pv_kwh:        float
    house_kwh:     float
    import_kwh:    float
    export_kwh:    float      # everything sent to the grid, a promised export included
    battery_kwh:   float      # into the battery positive, out negative, battery side
    event_kwh:     float = 0.0   # the part of export_kwh sent for a promised export


@dataclass(frozen=True)
class Plan:
    made_at:     datetime
    slots:       List[Slot] = field(default_factory=list)
    # Why the plan stops where it does, or why there is none. "" when it ran the
    # whole of what was asked.
    stopped:     str = ""
    reserve_pct: float = fs.DEFAULT_RESERVE_PCT
    # The battery's own reserve. reserve_pct is what the plan may not go below, and
    # a power cut, a storm or a flood warning lifts that for a while (to 50%).
    own_reserve_pct: float = fs.DEFAULT_RESERVE_PCT
    # Where the published prices end, when the plan goes on past them on today's.
    # None when the prices reach the end of the plan.
    assumed_from: Optional[datetime] = None
    # When the power-cut hold this plan was made with ends (Hold.until), or None.
    no_sale_until: Optional[datetime] = None
    # What this plan leaves out because of that hold, beside NOT_IN_PLAN.
    left_out: tuple = ()

    @property
    def available(self):
        return bool(self.slots)


@dataclass(frozen=True)
class Hold:
    """The supervisor standing aside for a while after a power cut."""
    until:       datetime   # UTC, to the minute: Flux sells nothing before it
    floor_pct:   float      # the planner's floor without the power cut's lift
    release_pct: float      # below this level a grid event sends nothing out either


# ============================================================
# One half hour of energy
# ============================================================

def _slot_energy(site, decision, energy, hours, house, pv, event, free):
    """(energy after, import kWh, export kWh, event export kWh) for one slot
    under one decision.

    Mirrors flux_strategy.walk() step for step, adding the floor the battery
    stops at, the grid totals and the site's export limit. All figures are kWh;
    `energy` is battery side. The event export is part of the export figure.

    THE EXPORT LIMIT. The inverter holds the meter at the site's limit whatever
    the battery is asked for (flux_strategy._export_plan: full battery power is
    requested and register 40038 caps the grid). So a sale moves at most the
    limit to the grid, less the spare sun already going there, and the battery
    gives the house's draw on top. Sun that neither the house, the battery nor
    the limit can take is not generated, and is not counted as sold.
    """
    eff      = site.one_way_efficiency
    capacity = site.capacity_kwh
    mode     = decision.mode
    floor    = capacity * float(decision.household_floor_pct) / 100.0
    max_in   = site.charge_power_w / 1000.0 * hours
    max_out  = site.discharge_power_w / 1000.0 * hours
    room     = max(0.0, site.export_limit_w / 1000.0 * hours)   # grid export left
    imported = 0.0
    exported = 0.0

    direct    = min(pv, house)
    surplus   = pv - direct
    house_rem = house - direct
    out_left  = max_out

    # A promised export: the sun first, then the battery, whatever the mode.
    from_pv   = min(surplus, event)
    surplus  -= from_pv
    exported += from_pv
    event_rem = event - from_pv
    if event_rem > 0:
        take = min(event_rem / eff, energy, out_left)
        energy   -= take
        out_left -= take
        exported += take * eff
    for_event = exported
    room = max(0.0, room - exported)

    free_step = free > 0 and event <= 0

    if mode == fs.MODE_EXPORT:
        # The sale. Nothing charges, so the spare sun goes to the grid first;
        # the battery then feeds the house and fills what is left of the limit,
        # down to the level the decision holds back.
        sun_out    = min(surplus, room)
        room      -= sun_out
        sell_floor = capacity * float(decision.discharge_cutoff_pct) / 100.0
        out = min(decision.discharge_limit_w / 1000.0 * hours, out_left,
                  max(0.0, energy - sell_floor), (house_rem + room) / eff)
        energy   -= out
        delivered = out * eff
        to_house  = min(delivered, house_rem)
        imported += house_rem - to_house
        exported += (delivered - to_house) + sun_out
        return energy, imported, exported, for_event

    battery_serves = mode in (fs.MODE_SUPPLY_HOUSE, fs.MODE_SOLAR) and not free_step
    if battery_serves and house_rem > 0:
        take = min(house_rem / eff, max(0.0, energy - floor), out_left)
        energy    -= take
        house_rem -= take * eff
    imported += max(0.0, house_rem)

    if mode == fs.MODE_SUPPLY_HOUSE:
        # Charge limit zero through the peak: spare sun goes to the grid.
        exported += min(surplus, room)
        return energy, imported, exported, for_event

    # Spare sun charges the battery, within the charge rate and the room left.
    pv_in = min(surplus, max_in, max(0.0, capacity - energy) / eff)
    energy   += pv_in * eff
    exported += min(surplus - pv_in, room)

    grid_in = 0.0
    if mode == fs.MODE_CHARGE:
        target  = capacity * float(decision.charge_cutoff_pct) / 100.0
        grid_in = min(decision.charge_limit_w / 1000.0 * hours, max(0.0, max_in - pv_in),
                      max(0.0, target - energy) / eff)
    elif free_step:
        grid_in = min(free, max(0.0, max_in - pv_in), max(0.0, capacity - energy) / eff)
    if grid_in > 0:
        energy    = min(capacity, energy + grid_in * eff)
        imported += grid_in
    return energy, imported, exported, for_event


# ============================================================
# The plan
# ============================================================

def _next_edge(moment):
    """The next clock half hour after `moment` (UTC)."""
    base = moment.replace(minute=0, second=0, microsecond=0)
    for minutes in (SLOT_MINUTES, 2 * SLOT_MINUTES):
        edge = base + timedelta(minutes=minutes)
        if edge > moment:
            return edge
    return base + timedelta(hours=1)


def _prices_ahead(bands, horizon):
    """(the bands for the slots after the first, where the published prices end).

    The plan prices every slot from today's six Flux prices, tomorrow's slots too.
    All that stopped it was how far Octopus had published. The next day's prices
    come late in the morning, so from sunrise until then the plan ended at 2am,
    before the charge, and could not say what the battery would hold at the next
    sunrise. CliveS, 22-12-2026: let it run on today's prices until they arrive.

    Only the plan does this. The supervisor and the plan's first slot go by the
    bands they were given, so with neither side of tomorrow's prices out the battery
    still waits for them. (With one side out the supervisor goes on with the last
    known prices for the other: plugin_flux._flux_planning_spans, 5.129.1.) The
    second value is None when the prices reach `horizon`.
    """
    if bands is None or bands.covers_until >= horizon:
        return bands, None
    return replace(bands, covers_until=horizon + timedelta(days=1)), bands.covers_until


def build(inputs, hours=DEFAULT_HOURS, later_pv=None, hold=None):
    """The plan from `inputs.now` for up to `hours` hours. Never raises.

    `inputs` is the FluxInputs the supervisor would plan on right now. The first
    slot's decision is therefore the one the planner gives the supervisor for
    the same reading. (The plan can be up to five minutes old, and it does not
    know whether something else has the inverter: the publisher adds that.)

    `later_pv` is the solar forecast for the slots after the first: the same
    forecast with the days after tomorrow added. The supervisor's own forecast
    stops at the end of tomorrow, which is all it needs today. Asked about 2am
    tomorrow, the planner looks a day past that, so without the further days
    every plan made after 2am would stop at 2am tomorrow, before the charge.

    Past the last price Octopus has published, the slots after the first go on
    with today's prices: see _prices_ahead().

    `hold` is the supervisor standing aside after a power cut. Until it ends the
    manager runs the house and Flux sells nothing, whatever the planner says. The
    night charge stays in the plan, because the manager buys one when the supervisor
    cannot, though by its own sum, which leaves out what Flux buys to sell. A half
    hour is split where the hold ends, as the sale can start there.
    """
    until = hold.until if hold is not None else None
    try:
        return replace(_build(inputs, hours, later_pv, hold), no_sale_until=until)
    except Exception as exc:                                    # noqa: BLE001
        made = getattr(inputs, "now", None) or datetime.now(timezone.utc)
        return Plan(made_at=made, stopped=f"the plan could not be worked out ({exc})",
                    no_sale_until=until)


def _build(inputs, hours, later_pv=None, hold=None):
    if hold is not None:
        inputs = replace(inputs, site=replace(inputs.site, policy_floor_pct=hold.floor_pct))
    now = inputs.now.astimezone(timezone.utc)
    hours = max(1.0, min(float(hours), float(MAX_HOURS)))
    horizon = now + timedelta(hours=hours)
    first = fs.plan(inputs)
    if first.deferred:
        return Plan(made_at=now, stopped=_why(first.reason))

    site     = inputs.site
    capacity = site.capacity_kwh
    energy   = capacity * float(inputs.soc_pct) / 100.0
    tz       = inputs.local_tz
    today    = now.astimezone(tz).date()
    paused   = inputs.sale_paused_at
    pv_later = later_pv if later_pv is not None else inputs.pv
    bands_later, published_to = _prices_ahead(inputs.bands, horizon)
    slots    = []
    left_out = []
    stopped  = ""
    cursor   = now
    decision = first
    while cursor < horizon:
        end  = min(_next_edge(cursor), horizon)
        held = hold is not None and cursor < hold.until
        if held:
            end = min(end, hold.until)
        if cursor > now:
            soc = max(0.0, min(100.0, energy / capacity * 100.0))
            span_h  = (end - cursor).total_seconds() / 3600.0
            pv_w    = pv_later.kwh_between(cursor, end) / span_h * 1000.0
            house_w = inputs.house.kwh_between(cursor, end) / span_h * 1000.0
            decision = fs.plan(replace(
                inputs, now=cursor, soc_pct=soc, pv=pv_later, bands=bands_later,
                flows=fs.FluxFlows(pv_w=pv_w, house_w=house_w,
                                   grid_w=house_w - pv_w),
                telemetry_age_s=0.0, flows_age_s=0.0,
                # A top-up at the day rate is a fact about one day, not the next.
                day_rate_import_today=(inputs.day_rate_import_today
                                       and cursor.astimezone(tz).date() == today),
                sale_paused_at=paused))
            if decision.deferred:
                stopped = _why(decision.reason).replace("the present moment", "that time")
                break
        if held and decision.mode not in (fs.MODE_CHARGE, fs.MODE_HOLD):
            # The manager has the inverter: the battery runs the house, and spare sun
            # charges it even in the peak, where the supervisor would send it out.
            decision = replace(
                decision, mode=fs.MODE_SOLAR, sale_tail=False,
                reason=f"the Flux controller stands aside until "
                       f"{spoken_time(hold.until, tz, now)} because of a power cut "
                       f"earlier, so it sells nothing before then")
        # The supervisor keeps the time a sale stopped for being too small and
        # hands it back, and forgets it once a sale is running again
        # (plugin_flux._flux_supervisor_step). The planner itself checks the time
        # belongs to the current peak.
        if decision.sale_tail:
            paused = cursor
        elif decision.mode == fs.MODE_EXPORT:
            paused = None

        span_h = (end - cursor).total_seconds() / 3600.0
        house  = inputs.house.kwh_between(cursor, end)
        pv     = (pv_later if cursor > now else inputs.pv).kwh_between(cursor, end)
        event  = fs.commitment_energy_kwh(inputs.commitments, cursor, end, "export")
        free   = fs.commitment_energy_kwh(inputs.commitments, cursor, end, "import")
        if held and event > 0 and energy < capacity * hold.release_pct / 100.0:
            # The manager stands a grid event down as well, unless the day's sun has let
            # selling go early (_solar_refill_releases_lockout), which is not known here.
            event = 0.0
            if not any("grid event" in item for item in left_out):
                left_out.append(f"the grid event from {spoken_time(cursor, tz, now)}, which "
                                f"may send nothing out so soon after a power cut while the "
                                f"battery is under {hold.release_pct:.0f}%")
        if held and decision.mode == fs.MODE_CHARGE and MANAGERS_CHARGE not in left_out:
            left_out.append(MANAGERS_CHARGE)
        before = energy
        energy, imported, exported, for_event = _slot_energy(
            site, decision, energy, span_h, house, pv, event, free)
        energy = max(0.0, min(capacity, energy))
        slots.append(Slot(
            start=cursor, end=end, action=_MODE_ACTION.get(decision.mode, ACTION_SELF),
            reason=decision.reason,
            soc_start_pct=round(before / capacity * 100.0, 1),
            soc_end_pct=round(energy / capacity * 100.0, 1),
            pv_kwh=round(pv, 3), house_kwh=round(house, 3),
            import_kwh=round(imported, 3), export_kwh=round(exported, 3),
            battery_kwh=round(energy - before, 3), event_kwh=round(for_event, 3)))
        cursor = end
    ran_on = published_to is not None and bool(slots) and slots[-1].end > published_to
    return Plan(made_at=now, slots=slots, stopped=stopped,
                reserve_pct=fs.reserve_floor_pct(site),
                own_reserve_pct=float(site.reserve_pct),
                assumed_from=published_to if ran_on else None, left_out=tuple(left_out))


def _why(reason):
    """A planner's deferral reason without its "no Flux decision - " opening."""
    text = str(reason or "").strip()
    prefix = "no Flux decision - "
    return text[len(prefix):] if text.startswith(prefix) else text


# ============================================================
# The plan at the next sunrise
# ============================================================

SUNRISE_HEIGHT_DEG  = -0.833    # the sun's top edge on the horizon
DAWN_PLAN_MAX_AGE_S = 900       # three missed five-minute plans: too old to quote
# The plan runs 24 hours. From the middle of June to the end of December each sunrise
# comes up to two minutes later than the last, and a plan is up to five minutes old,
# so for a few minutes after sunrise it ends just short of the next one. Its last
# level is the level then, to within about half a percent.
DAWN_PAST_END       = timedelta(minutes=10)
# The cheap hours by the house's clock, as each half hour's "local" writes it.
NIGHT_CHARGE_FROM   = f"{fs.FLUX_CHEAP_START:%H:%M}"
NIGHT_CHARGE_TO     = f"{fs.FLUX_CHEAP_END:%H:%M}"


def next_sunrise(after, latitude, longitude):
    """The first sunrise after `after` (aware UTC), to the second. None when the
    sun does not rise in the next 48 hours."""
    def _up(moment):
        return sun_position(moment, latitude, longitude)[0] > SUNRISE_HEIGHT_DEG

    low, low_up = after, _up(after)
    for _ in range(288):
        high = low + timedelta(minutes=10)
        high_up = _up(high)
        if high_up and not low_up:
            while high - low > timedelta(seconds=1):
                middle = low + (high - low) / 2
                if _up(middle):
                    high = middle
                else:
                    low = middle
            return high.replace(microsecond=0)
        low, low_up = high, high_up
    return None


def at_sunrise(payload, now, sunrise, max_age_s=DAWN_PLAN_MAX_AGE_S):
    """What the published plan (to_dict) says about the battery at `sunrise`.

    None when the plan cannot answer: none, held over from an earlier pass, too
    old, or not reaching that far (to within DAWN_PAST_END). Otherwise {"soc_pct": the level at sunrise,
    "after_charge": True when the plan fills the battery from the grid in the
    cheap hours of the night between now and then,
    "viable": True when the level stays above the battery's own reserve all the way there,
    None when the plan names no reserve}.
    """
    if not isinstance(payload, dict) or not payload.get("available") \
            or payload.get("heldBecause"):
        return None

    def _when(text):
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))

    try:
        if not -60.0 <= (now - _when(payload["madeAt"])).total_seconds() <= max_age_s:
            return None
        levels, charged, ends = [], 0.0, None

        def _answer(level):
            levels.append(level)
            # Its own reserve: coming down to what is held back after a power cut
            # or in a storm is not running out.
            reserve = payload.get("ownReservePct", payload.get("reservePct"))
            return {
                "soc_pct":      level,
                "after_charge": charged > NOTHING_KWH,
                "viable":       (None if reserve is None
                                 else min(levels) > float(reserve)),
            }

        for slot in payload["slots"]:
            start, end = _when(slot["start"]), _when(slot["end"])
            if end <= now:
                continue
            first, last = float(slot["socStartPct"]), float(slot["socEndPct"])

            def _level(moment):
                share = (moment - start) / (end - start)
                return first + (last - first) * max(0.0, min(1.0, share))

            if not levels:
                levels.append(_level(now))
            clock = str(slot.get("local") or "")[-5:]
            if NIGHT_CHARGE_FROM <= clock < NIGHT_CHARGE_TO and last > first:
                charged += float(slot["importKwh"])
            if end >= sunrise:
                if start > sunrise:
                    return None
                return _answer(_level(sunrise))
            levels.append(last)
            ends = end
        if ends is not None and sunrise - ends < DAWN_PAST_END:
            return _answer(levels[-1])
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    return None


# ============================================================
# What the plan says
# ============================================================

def summary(plan):
    """The plan's headline facts, or None when there is no plan.

    full_at is None when the battery does not reach FULL_PCT in the plan, and
    full_now says it is there already.

    THE LOW POINT is where the level stops falling and turns, not simply the
    smallest figure in the plan. A plan cut off while the battery is still
    falling has its smallest figure at its own moving end: a time that changes
    with every plan and is not a low at all. So a final fall is left out
    (`falling_at_end`), and the low point is the lowest level before it. When
    the battery falls from now to the end there is no low point: lowest_at is
    None and lowest_pct is the level at the end.
    """
    if not plan.available:
        return None
    slots  = plan.slots
    levels = [(slots[0].start, slots[0].soc_start_pct)] + [(s.end, s.soc_end_pct) for s in slots]
    highest = max(levels, key=lambda p: p[1])
    turn = len(levels) - 1                  # where the final fall starts
    while turn > 0 and levels[turn - 1][1] > levels[turn][1]:
        turn -= 1
    falling_at_end = turn < len(levels) - 1
    if falling_at_end and turn == 0:
        lowest = (None, levels[-1][1])
    else:
        lowest = min(levels[:turn + 1], key=lambda p: p[1])
    full_at = next((s.end for s in slots if s.soc_end_pct >= FULL_PCT), None)
    return {
        "from":           slots[0].start,
        "to":             slots[-1].end,
        "soc_now_pct":    slots[0].soc_start_pct,
        "full_now":       slots[0].soc_start_pct >= FULL_PCT,
        "full_at":        full_at,
        "lowest_pct":     lowest[1],
        "lowest_at":      lowest[0],
        "lowest_is_now":  lowest[0] is not None and lowest[0] == slots[0].start,
        "falling_at_end": falling_at_end,
        "highest_pct":    highest[1],
        "highest_at":     highest[0],
        "highest_is_now": highest[0] == slots[0].start,
        "end_pct":        slots[-1].soc_end_pct,
        "min_pct":        min(level for _at, level in levels),
        "pv_kwh":         sum(s.pv_kwh for s in slots),
        "house_kwh":      sum(s.house_kwh for s in slots),
        "import_kwh":     sum(s.import_kwh for s in slots),
        "export_kwh":     sum(s.export_kwh for s in slots),
        "event_kwh":      sum(s.event_kwh for s in slots),
    }


def runs(plan):
    """Neighbouring slots with the same action, joined: a list of dicts."""
    out = []
    for slot in plan.slots:
        if out and out[-1]["action"] == slot.action:
            run = out[-1]
            run["end"]         = slot.end
            run["soc_end_pct"] = slot.soc_end_pct
            run["low_pct"]     = min(run["low_pct"], slot.soc_end_pct)
            run["high_pct"]    = max(run["high_pct"], slot.soc_end_pct)
            for key in ("pv_kwh", "house_kwh", "import_kwh", "export_kwh", "event_kwh"):
                run[key] += getattr(slot, key)
        else:
            out.append({
                "action": slot.action, "start": slot.start, "end": slot.end,
                "reason": slot.reason,
                "soc_start_pct": slot.soc_start_pct, "soc_end_pct": slot.soc_end_pct,
                "low_pct": min(slot.soc_start_pct, slot.soc_end_pct),
                "high_pct": max(slot.soc_start_pct, slot.soc_end_pct),
                "pv_kwh": slot.pv_kwh, "house_kwh": slot.house_kwh,
                "import_kwh": slot.import_kwh, "export_kwh": slot.export_kwh,
                "event_kwh": slot.event_kwh,
            })
    return out


def spoken_time(moment, tz, relative_to=None):
    """A time as a person says it: "2am", "4:30pm", "midnight tonight", "2am tomorrow"."""
    local = moment.astimezone(tz)
    hour, minute = local.hour, local.minute
    midnight = hour == 0 and minute == 0
    if midnight:
        text = "midnight"
    elif hour == 12 and minute == 0:
        text = "12 noon"
    else:
        suffix = "am" if hour < 12 else "pm"
        shown  = hour % 12 or 12
        text   = f"{shown}{suffix}" if minute == 0 else f"{shown}:{minute:02d}{suffix}"
    if relative_to is not None:
        days = (local.date() - relative_to.astimezone(tz).date()).days
        if days == 1:
            # The midnight that starts tomorrow is tonight's: "midnight tomorrow"
            # reads as the one a day later.
            text += " tonight" if midnight else " tomorrow"
        elif days > 1:
            text += f" on {local:%A}"
    return text


NOTHING_KWH = 0.05      # below this an amount of energy is "nothing"


def _kwh(value):
    """A kWh figure as a person says it: "6 kWh", "0.4 kWh". Halves round up, so
    a figure and the total it belongs to are rounded the same way."""
    value = float(value)
    if value >= 1.95:                       # rounded once, from the figure itself
        return f"{int(value + 0.5)} kWh"
    return f"{int(value * 10.0 + 0.5) / 10.0:.1f} kWh"


def _about(value):
    """"about 6 kWh", or "nothing" for an amount too small to name."""
    return "nothing" if value < NOTHING_KWH else f"about {_kwh(value)}"


def _pct(value):
    return f"{value:.0f}%"


def _ends_lower(head):
    """True when the plan ends below its low point by enough to show: the two
    figures differ as they are written, not only in their decimals."""
    return (head["lowest_at"] is not None and head["falling_at_end"]
            and head["end_pct"] < head["lowest_pct"]
            and _pct(head["end_pct"]) != _pct(head["lowest_pct"]))


def sentences(plan, tz):
    """The plan in plain English, one sentence to a line. ASCII only."""
    if not plan.available:
        return [f"There is no plan at the moment: {plan.stopped or 'nothing to plan on'}."]
    head = summary(plan)
    made = plan.made_at
    lines = [f"The plan from {spoken_time(head['from'], tz)} to "
             f"{spoken_time(head['to'], tz, made)}, with the battery at "
             f"{_pct(head['soc_now_pct'])} now."]
    for run in runs(plan):
        end   = spoken_time(run["end"], tz, made)
        # "From 2am to 5am tomorrow", not "from 2am tomorrow to 5am tomorrow".
        same_day = (run["start"].astimezone(tz).date() == run["end"].astimezone(tz).date())
        start = spoken_time(run["start"], tz, None if same_day else made)
        words = ACTION_WORDS[run["action"]]
        line  = f"From {start} to {end}: {words}."
        a, b  = run["soc_start_pct"], run["soc_end_pct"]
        if run["action"] == ACTION_CHARGE:
            line += f" The battery goes from {_pct(a)} to {_pct(b)}"
            line += (f", buying about {_kwh(run['import_kwh'])}."
                     if run["import_kwh"] >= NOTHING_KWH else ".")
        elif run["action"] == ACTION_SELL:
            line += f" The battery goes from {_pct(a)} to {_pct(b)}"
            line += (f", selling about {_kwh(run['export_kwh'])}."
                     if run["export_kwh"] >= NOTHING_KWH else ".")
        elif run["action"] == ACTION_HOLD:
            line += f" The battery stays at about {_pct(b)}."
        else:
            if abs(b - a) < 1.0 and run["high_pct"] - run["low_pct"] < 2.0:
                line += f" The battery stays at about {_pct(b)}"
            elif run["high_pct"] > max(a, b) + 2.0:
                line += (f" The battery goes from {_pct(a)} up to "
                         f"{_pct(run['high_pct'])} and back to {_pct(b)}")
            elif run["low_pct"] < min(a, b) - 2.0:
                line += (f" The battery goes from {_pct(a)} down to "
                         f"{_pct(run['low_pct'])} and back to {_pct(b)}")
            else:
                line += f" The battery goes from {_pct(a)} to {_pct(b)}"
            extras = []
            spare_sun = run["export_kwh"] - run["event_kwh"]
            if run["pv_kwh"] >= 0.5:
                extras.append(f"about {_kwh(run['pv_kwh'])} of sun is forecast")
            if run["import_kwh"] >= 0.5:
                extras.append(f"about {_kwh(run['import_kwh'])} comes from the grid")
            if run["event_kwh"] >= 0.5:
                extras.append(f"about {_kwh(run['event_kwh'])} goes to the grid for "
                              f"a grid event")
            if spare_sun >= 0.5:
                extras.append(f"about {_kwh(spare_sun)} of spare sun goes to the grid")
            line += ("; " + _join(extras) + "." if extras else ".")
        lines.append(line)
    if head["full_now"]:
        full = "The battery is full now."
    elif head["full_at"] is not None:
        full = f"The battery is about full by {spoken_time(head['full_at'], tz, made)}."
    elif head["highest_is_now"]:
        full = (f"The battery does not fill in this plan: it is at its highest now, "
                f"at {_pct(head['highest_pct'])}.")
    else:
        full = (f"The battery does not fill in this plan: the most it holds is "
                f"{_pct(head['highest_pct'])}, at about "
                f"{spoken_time(head['highest_at'], tz, made)}.")
    reserve = f"against a reserve of {_pct(plan.reserve_pct)}"
    if head["lowest_at"] is None:
        low = (f"It falls all the way through this plan, to {_pct(head['end_pct'])} "
               f"at the end, {reserve}.")
    elif head["lowest_is_now"] and _ends_lower(head):
        # It rises or holds first, so "lowest now" would be true and no use: say the end.
        low = (f"It is at {_pct(head['lowest_pct'])} now and ends this plan lower, at "
               f"{_pct(head['end_pct'])} and still falling, {reserve}.")
    else:
        when = ("now" if head["lowest_is_now"]
                else f"at about {spoken_time(head['lowest_at'], tz, made)}")
        low = f"It is lowest {when}, at {_pct(head['lowest_pct'])}, {reserve}."
        if _ends_lower(head):
            low += (f" It is lower still when the plan ends, at "
                    f"{_pct(head['end_pct'])}, and falling.")
    lines.append(f"{full} {low}")
    sun = ("no sun is forecast" if head["pv_kwh"] < NOTHING_KWH
           else f"about {_kwh(head['pv_kwh'])} of sun is forecast")
    lines.append(f"Over the whole plan the house uses {_about(head['house_kwh'])}, "
                 f"{sun}, {_about(head['import_kwh'])} comes from the grid and "
                 f"{_about(head['export_kwh'])} goes to it.")
    if plan.assumed_from is not None:
        lines.append(f"No prices have come from Octopus beyond "
                     f"{spoken_time(plan.assumed_from, tz, made)} yet, so from then on "
                     f"the plan uses today's.")
    if plan.stopped:
        lines.append(f"The plan stops at {spoken_time(head['to'], tz, made)} because "
                     f"{plan.stopped}.")
    left_out = NOT_IN_PLAN + tuple(plan.left_out)
    count    = {3: "three", 4: "four", 5: "five"}.get(len(left_out), len(left_out))
    lines.append(f"This plan leaves out {count} things.")
    lines.extend(f"It leaves out {item}." for item in left_out)
    return lines


def _join(items):
    """"a", "a and b", "a, b and c"."""
    items = [str(i) for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def lowest_words(head, tz, made):
    """When the battery is lowest, for a device state: "2am tomorrow", "now", or
    "after this plan ends" when it is still falling at the end."""
    if head["lowest_at"] is None:
        return "after this plan ends"
    if head["lowest_is_now"]:
        return "now"
    return spoken_time(head["lowest_at"], tz, made)


def headline(plan, tz):
    """One sentence for a device state: what happens next and where the battery goes."""
    if not plan.available:
        return f"No plan: {plan.stopped or 'nothing to plan on'}."
    made  = plan.made_at
    joined = runs(plan)
    now_run = joined[0]
    text = (f"{ACTION_WORDS[now_run['action']].capitalize()} until "
            f"{spoken_time(now_run['end'], tz, made)}")
    if len(joined) > 1:
        text += f", then {ACTION_WORDS[joined[1]['action']]}"
    head = summary(plan)
    ends_lower = _ends_lower(head)
    if head["lowest_at"] is None or (head["lowest_is_now"] and ends_lower):
        text += f". Still falling when the plan ends, at {_pct(head['end_pct'])}."
    elif head["lowest_is_now"]:
        text += f". Lowest now, at {_pct(head['lowest_pct'])}."
    else:
        text += (f". Lowest {_pct(head['lowest_pct'])} at about "
                 f"{spoken_time(head['lowest_at'], tz, made)}.")
        if ends_lower:
            text += f" Lower still, {_pct(head['end_pct'])} and falling, when the plan ends."
    return text


# ============================================================
# The plan as data, for /api/plan and the file
# ============================================================

def _iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_dict(plan, tz):
    """The plan as JSON-ready data. Times are UTC ISO strings; each slot also
    carries its London wall time, so a reader need not convert."""
    head = summary(plan)
    out = {
        "version":     1,
        "madeAt":      _iso(plan.made_at),
        "available":   plan.available,
        "stopped":     plan.stopped,
        # Where the published prices end, when the plan goes on past them on today's.
        "pricesAssumedFrom": _iso(plan.assumed_from) if plan.assumed_from else None,
        # After a power cut: when Flux may sell again. The plan has this in it.
        "noSaleUntil": _iso(plan.no_sale_until) if plan.no_sale_until else None,
        "reservePct":  plan.reserve_pct,
        # The battery's own reserve, where a power cut or a storm has lifted the plan's.
        "ownReservePct": plan.own_reserve_pct,
        "slotMinutes": SLOT_MINUTES,
        "notInPlan":   list(NOT_IN_PLAN) + list(plan.left_out),
        "sentences":   sentences(plan, tz),
        "headline":    headline(plan, tz),
        "summary":     None,
        "runs":        [],
        "slots":       [],
    }
    if head is None:
        return out
    out["summary"] = {
        "from":         _iso(head["from"]),
        "to":           _iso(head["to"]),
        "socNowPct":    head["soc_now_pct"],
        "fullNow":      head["full_now"],
        "fullAt":       _iso(head["full_at"]) if head["full_at"] else None,
        "fullAtLocal":  (spoken_time(head["full_at"], tz, plan.made_at)
                         if head["full_at"] else None),
        # The low point: where the level turns, not the plan's moving end.
        # lowestAt is null when the battery falls from now to the end of the plan.
        "lowestPct":    head["lowest_pct"],
        "minPct":       head["min_pct"],
        "lowestAt":     _iso(head["lowest_at"]) if head["lowest_at"] else None,
        "lowestAtLocal": lowest_words(head, tz, plan.made_at),
        "fallingAtEnd": head["falling_at_end"],
        "highestPct":   head["highest_pct"],
        "highestAt":    _iso(head["highest_at"]),
        "endPct":       head["end_pct"],
        "pvKwh":        round(head["pv_kwh"], 1),
        "houseKwh":     round(head["house_kwh"], 1),
        "importKwh":    round(head["import_kwh"], 1),
        "exportKwh":    round(head["export_kwh"], 1),
        "eventExportKwh": round(head["event_kwh"], 1),
    }
    for run in runs(plan):
        out["runs"].append({
            "action": run["action"], "what": ACTION_WORDS[run["action"]],
            "start": _iso(run["start"]), "end": _iso(run["end"]),
            "reason": run["reason"],
            "socStartPct": run["soc_start_pct"], "socEndPct": run["soc_end_pct"],
            "pvKwh": round(run["pv_kwh"], 2), "houseKwh": round(run["house_kwh"], 2),
            "importKwh": round(run["import_kwh"], 2),
            "exportKwh": round(run["export_kwh"], 2),
            "eventExportKwh": round(run["event_kwh"], 2),
        })
    for slot in plan.slots:
        out["slots"].append({
            "start": _iso(slot.start), "end": _iso(slot.end),
            "local": slot.start.astimezone(tz).strftime("%Y-%m-%d %H:%M"),
            "action": slot.action,
            "socStartPct": slot.soc_start_pct, "socEndPct": slot.soc_end_pct,
            "pvKwh": slot.pv_kwh, "houseKwh": slot.house_kwh,
            "importKwh": slot.import_kwh, "exportKwh": slot.export_kwh,
            "batteryKwh": slot.battery_kwh, "eventExportKwh": slot.event_kwh,
        })
    return out
