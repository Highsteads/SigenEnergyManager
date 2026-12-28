#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    happy_hour_booking.py
# Description: Decides which Octopus Weekend Happy Hour slots to book, and says so
#              in plain English. Pure: slots, tokens, a solar forecast, the house
#              profile and the battery in; a booking plan and its messages out.
# Author:      CliveS & Claude Opus 5.5; Claude Opus 5.6 (5.157.2)
# Date:        28-12-2026 (1.4, Claude Fable 5.2); 29-11-2026 (1.5, Claude Opus 5.5)
# Version:     1.5  (SigenEnergyManager 5.150.0: the hours are chosen by the battery's free
#              energy plus the house's own load in them, so the Sunday wash and roast count;
#              whether to book is still the battery's figure)
#              1.4  (SigenEnergyManager 5.145.1: the result note prices the free hour as the credit
#              ledger does, and its title is singular for one hour)
#
# SigenEnergyManager 5.112.0. The rules, agreed with CliveS on 22-Sep-2026:
#
#   * Two free hours on any Sunday the battery can actually use them. That is
#     judged by SIMULATING the day with the free hours in it, using the Flux
#     planner's own walk: the free energy the battery would take, less any
#     sunshine the free energy would push out to the grid. On a bright day the
#     roof fills the battery anyway, and a free hour then mostly exports the
#     day's own solar at the day rate, which is why the tokens are held back.
#   * Every token spent by the last Sunday before the offer ends. A token held
#     past that is simply lost, so once the Sundays left cannot absorb the hours
#     held, the surplus is booked regardless of the weather.
#   * Nothing is ever cancelled. The API offers a cancellation, but whether it
#     hands the tokens back is not documented and has not been measured. So a
#     booking is only made when it is meant, and a later forecast that turns
#     brighter is lived with rather than undone.
#
# Octopus's own rules, read 22-Sep-2026 (octopus.energy/saving-sessions/
# weekend-happy-hours/, re-read 28-Oct-2026): slots are announced on Thursdays,
# generally Sunday 11am to 3pm in one-hour slots; places per slot are limited;
# you may book up to five minutes before a slot starts; up to two in one day;
# everything the house imports in the hour is free up to 16 kWh. From 1 November
# the scheme is a token scheme: one token per successful Power Down, two (or
# three on a dearer weekend) per hour, tokens expire 14 February 2027, and the
# odd Saturday slot and off-hours windows may appear. Saturdays are NOT counted
# as later chances below; see sundays_after.

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from itertools import combinations
from typing import Optional, Tuple

import flux_strategy as fs


MAX_HOURS_PER_DAY       = 2                      # "You can use up to two in one day"
MAX_HOURS_PER_WEEKEND   = 2                      # "You can use up to two per weekend" (28-10-2026)
MIN_USEFUL_KWH_PER_HOUR = 5.0                    # about half of what an hour can bring in
BOOKING_LEAD            = timedelta(minutes=5)   # "up to 5 minutes before ... starts"
FAIR_USE_KWH_PER_HOUR   = 16.0                   # "free up to 16kWh" an hour

# Outcomes. Only BOOK changes anything; the rest say why nothing was booked.
BOOK             = "book"
HOLD_BRIGHT      = "hold_bright"        # the battery could not use enough of it
HOLD_NO_FORECAST = "hold_no_forecast"   # the forecast does not reach the day yet
NO_TOKENS        = "no_tokens"          # not enough for an hour, or not reported
DAY_FULL         = "day_full"           # two hours already booked for the day
NOTHING_BOOKABLE = "nothing_bookable"   # every slot full, refused or too close
UNKNOWN_COST     = "unknown_cost"       # the token price of an hour is not set

_NUMBER_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven",
                 "eight", "nine", "ten", "eleven", "twelve")


@dataclass(frozen=True)
class Slot:
    """One Happy Hour slot as Octopus announced it. Times are aware (UTC)."""
    event_id: str
    code:     str
    start:    datetime
    end:      datetime
    capacity: Optional[str] = None
    booked:   bool          = False

    @property
    def hours(self):
        return max(0.0, (self.end - self.start).total_seconds() / 3600.0)


@dataclass(frozen=True)
class BookingPlan:
    day:             date
    outcome:         str
    book:            Tuple[Slot, ...]  = ()
    booked:          Tuple[Slot, ...]  = ()
    forced:          bool              = False
    useful_kwh:      Optional[float]   = None   # what the battery could use of booked + book
    best_single_kwh: Optional[float]   = None   # what the best single new hour was worth
    hours_held:      int               = 0
    tokens:          Optional[int]     = None
    tokens_per_hour: int               = 2
    sundays_after:   int               = 0
    pv_day_kwh:      Optional[float]   = None


# ================================================================
# The calendar
# ================================================================

def sundays_after(day, scheme_end):
    """Sundays strictly after `day` and strictly before `scheme_end`.

    Only SUNDAYS count as later chances to spend a token. Octopus now say they
    will "look out for the odd Saturday session", which is occasional and not a
    regular slot, so a Saturday is not counted. Leaving one out is the cautious
    side: the worst case is spending an hour a week early, whereas counting a
    Saturday that never arrives loses tokens at the end. `scheme_end` is
    exclusive, 14 February 2027 is itself a Sunday, and "they expire on 14th
    February" does not settle it.
    """
    n = 0
    d = day + timedelta(days=1)
    while d < scheme_end:
        if d.weekday() == 6:
            n += 1
        d += timedelta(days=1)
    return n


def day_window(day, tz):
    """The stretch of `day` a free hour affects: 5am, when the overnight cheap
    charge ends, to 2am the next night, when the next one begins. UTC."""
    return (fs.local_wall(tz, day, time(5, 0)),
            fs.local_wall(tz, day + timedelta(days=1), time(2, 0)))


# ================================================================
# The value of a set of free hours
# ================================================================

def _free_commitments(slots, per_hour_kwh):
    return tuple(fs.EventCommitment(source="octopus", kind="import",
                                    start=s.start, end=s.end,
                                    energy_kwh=per_hour_kwh * s.hours,
                                    event_id=str(s.event_id))
                 for s in slots)


def useful_free_kwh(site, house, pv, slots, day, tz, per_hour_kwh,
                    start_kwh=None, now=None):
    """Free grid kWh the battery would really use; see free_energy_kwh."""
    return free_energy_kwh(site, house, pv, slots, day, tz, per_hour_kwh,
                           start_kwh=start_kwh, now=now)[0]


def free_energy_kwh(site, house, pv, slots, day, tz, per_hour_kwh,
                    start_kwh=None, now=None):
    """(battery kWh, house kWh): what booking `slots` would bring in free. 1.5.

    The first is useful_free_kwh's figure. The second is the house's own load in
    the free hours, which the grid serves for nothing: small on an ordinary
    Sunday, a few kWh over the wash or the roast. It decides WHICH hours to ask
    for, never WHETHER: the tokens are held back on a bright day because the
    battery cannot use the hour, and a busy kitchen does not change that.
    """
    """Free grid kWh the battery would really use, if `slots` were booked.

    Walks the day twice from the same starting charge, with and without the free
    hours, and returns the free energy taken LESS any extra sunshine it pushed
    out. That last part is the point: on a day the roof fills the battery by
    itself, a free hour mostly exports the day's own solar, and it should not
    look valuable just because the grid would happily send 10 kWh.

    `start_kwh` is the battery at the start of the walk. Left out, it is what the
    Flux planner itself would arrange: the least charge that keeps the house
    above the reserve until the free hour — which is what the overnight charge
    aims at now that it leaves room for booked hours. `now`, when later than
    5am on the day, starts the walk there instead (a decision made on the day).
    """
    a, b = day_window(day, tz)
    if now is not None and now > a:
        a = now
    if b <= a:
        return 0.0, 0.0
    booked  = fs.SimInputs(site=site, house=house, pv=pv,
                           commitments=_free_commitments(slots, per_hour_kwh))
    without = fs.SimInputs(site=site, house=house, pv=pv, commitments=())
    if start_kwh is None:
        floor = site.capacity_kwh * fs.reserve_floor_pct(site) / 100.0
        start_kwh, _infeasible = fs.required_start_kwh(booked, a, b, floor)
    with_r    = fs.walk(site, fs.build_steps(booked, a, b), start_kwh)
    without_r = fs.walk(site, fs.build_steps(without, a, b), start_kwh)
    pushed_out = max(0.0, with_r.spill_kwh - without_r.spill_kwh)
    return (max(0.0, with_r.free_in_kwh - pushed_out),
            max(0.0, with_r.free_house_kwh))


# ================================================================
# The decision
# ================================================================

def plan_day(*, day, slots, tokens, tokens_per_hour, now, tz, site, house, pv,
             per_hour_kwh, scheme_end, refused=(), start_kwh=None,
             min_useful_kwh=MIN_USEFUL_KWH_PER_HOUR, weekend_booked=0, used_today=0):
    """What to book on one day's slots. Pure; nothing here touches the account.

    `weekend_booked` is the hours already booked on the OTHER day of the same
    weekend. Octopus allow two a weekend, and from 1 November 2026 a weekend can
    have Saturday slots as well as Sunday ones, so a day's room is shared.

    `used_today` is the booked hours of this day that have already ended. `slots`
    holds only those still to come, so without it two used hours look like none.

    Order of thought:
      1. room — two hours a day and two a weekend at most, less any already booked
         or used;
      2. tokens — whole hours only, and none at all if Octopus did not say;
      3. which slots can still be booked — not full, not refused before, and
         more than five minutes from starting;
      4. how many hours MUST go today, because the Sundays left after it cannot
         absorb the rest before the offer ends;
      5. with a forecast: the best one and the best two slots by simulated
         useful energy, adding an hour only while it brings at least
         `min_useful_kwh`, then topped up to what must go today;
      6. without a forecast: only what must go today, latest slots first.
    """
    booked = tuple(sorted((s for s in slots if s.booked), key=lambda s: s.start))
    after  = sundays_after(day, scheme_end)
    plan   = BookingPlan(day=day, outcome="", booked=booked, tokens=tokens,
                         tokens_per_hour=int(tokens_per_hour or 0), sundays_after=after)

    taken = len(booked) + max(0, int(used_today or 0))
    room  = min(MAX_HOURS_PER_DAY - taken,
                MAX_HOURS_PER_WEEKEND - taken - max(0, int(weekend_booked or 0)))
    if room <= 0:
        return replace(plan, outcome=DAY_FULL)
    if not tokens_per_hour or int(tokens_per_hour) <= 0:
        return replace(plan, outcome=UNKNOWN_COST)
    if tokens is None:
        return replace(plan, outcome=NO_TOKENS)
    held = max(0, int(tokens) // int(tokens_per_hour))
    plan = replace(plan, hours_held=held)
    if held <= 0:
        return replace(plan, outcome=NO_TOKENS)

    refused    = {str(c) for c in (refused or ())}
    candidates = [s for s in slots
                  if not s.booked
                  and str(s.capacity or "").upper() != "FULL"
                  and str(s.code) not in refused
                  and s.start - BOOKING_LEAD > now]
    if not candidates:
        return replace(plan, outcome=NOTHING_BOOKABLE)

    n_max   = min(room, held, len(candidates))
    must    = max(0, held - MAX_HOURS_PER_DAY * after)
    n_force = min(must, n_max)

    pv_day = None
    a, _b = day_window(day, tz)
    midnight = fs.local_wall(tz, day + timedelta(days=1), time(0, 0))
    walk_from = max(a, now) if now is not None else a
    # Coverage is asked of the DAY, not of the whole walk. The walk runs on to
    # 2am for the house's sake, but the hours after midnight are dark, and the
    # furthest day a six-day forecast reaches has no buckets after its own
    # midnight — asking for them would refuse every last-day decision.
    covered = (pv is not None and house is not None and site is not None
               and walk_from < midnight and pv.covers(walk_from, midnight))
    if pv is not None:
        pv_day = pv.kwh_between(fs.local_wall(tz, day, time(0, 0)), midnight)
    plan = replace(plan, pv_day_kwh=(round(pv_day, 1) if covered else None))

    if not covered:
        if n_force > 0:
            pick = sorted(candidates, key=lambda s: s.start, reverse=True)[:n_force]
            return replace(plan, outcome=BOOK, forced=True,
                           book=tuple(sorted(pick, key=lambda s: s.start)))
        return replace(plan, outcome=HOLD_NO_FORECAST)

    def value(extra):
        battery, home = free_energy_kwh(site, house, pv, booked + tuple(extra), day, tz,
                                        per_hour_kwh, start_kwh=start_kwh, now=now)
        return round(battery, 2), round(home, 2)

    best = {0: ((), value(())[0] if booked else 0.0)}
    for n in range(1, n_max + 1):
        # 1.5: the hours are chosen by ALL the free energy, battery and house, so an
        # hour over the Sunday wash or the roast beats an equal one over an empty
        # kitchen; whether to book at all is still the battery's figure, below.
        # Ties go to the LATER slots: the battery has had longer to run down, and
        # the popular 11am slot (Octopus point IO Flux customers at it) is left
        # for others.
        scored = []
        for combo in combinations(candidates, n):
            battery, home = value(combo)
            scored.append((round(battery + home, 2), sum(s.start.timestamp() for s in combo),
                           combo, battery))
        options = sorted(scored, key=lambda o: (o[0], o[1]), reverse=True)
        best[n] = (options[0][2], options[0][3])

    chosen = 0
    for n in range(1, n_max + 1):
        if best[n][1] - best[n - 1][1] >= min_useful_kwh - 1e-9:
            chosen = n
        else:
            break
    n = max(chosen, n_force)
    if n == 0:
        return replace(plan, outcome=HOLD_BRIGHT, useful_kwh=best[0][1],
                       best_single_kwh=round(best[1][1] - best[0][1], 1))
    return replace(plan, outcome=BOOK, forced=n > chosen,
                   book=tuple(sorted(best[n][0], key=lambda s: s.start)),
                   useful_kwh=best[n][1],
                   best_single_kwh=round(best[1][1] - best[0][1], 1))


# ================================================================
# Plain English — ASCII only, sentences, every number with its meaning
# ================================================================

POUND = "\u00a3"


def number_words(n):
    """Small counts as a person says them: 'four tokens', not '4 tokens'."""
    n = int(n)
    return _NUMBER_WORDS[n] if 0 <= n < len(_NUMBER_WORDS) else str(n)


def _plural(n, word):
    return f"{number_words(n)} {word}{'' if int(n) == 1 else 's'}"


def _cap(text):
    """Capital first letter only. str.capitalize() lowers the rest, which turned
    'Sundays' into 'sundays' in the first draft of these messages."""
    return text[:1].upper() + text[1:]


def clock_words(dt_local):
    """'1pm', '11am', 'midday', '1:30pm' — never '13:00'."""
    h, m = dt_local.hour, dt_local.minute
    if m == 0 and h == 0:
        return "midnight"
    if m == 0 and h == 12:
        return "midday"
    suffix = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12}{suffix}" if m == 0 else f"{h12}:{m:02d}{suffix}"


def join_words(items):
    items = [str(i) for i in items]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def span_words(slots, tz):
    """'from 1pm to 3pm', merging slots that follow on; separate spans joined."""
    spans = []
    for s in sorted(slots, key=lambda s: s.start):
        if spans and spans[-1][1] == s.start:
            spans[-1] = (spans[-1][0], s.end)
        else:
            spans.append((s.start, s.end))
    return join_words(f"from {clock_words(a.astimezone(tz))} to {clock_words(b.astimezone(tz))}"
                      for a, b in spans)


def day_words(day, today):
    """today, tomorrow, or the day named. `today` None means there is no day to
    count from (a note that may be read on a later day than it was written), so
    the day is always named."""
    if today is not None:
        if day == today:
            return "today"
        if day == today + timedelta(days=1):
            return "tomorrow"
    return f"{day:%A} {day.day} {day:%B}"


def _end_words(scheme_end):
    return f"{scheme_end.day} {scheme_end:%B}"


def _kwh(x):
    return f"{x:.0f} kWh"


def _plain(x, places=1):
    """A figure as a person writes it: "25p" not "25.0p", "11.3" kept."""
    text = f"{float(x):.{places}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def booked_message(plan, tz, today, scheme_end):
    """(title, body) for slots the plugin has just booked."""
    slots   = tuple(plan.booked) + tuple(plan.book)
    hours   = len(plan.book)            # booked NOW, and what the tokens paid for
    total   = len(slots)                # everything booked for the day
    when    = day_words(plan.day, today)
    title   = (f"Free electricity booked for {when}" if when in ("today", "tomorrow")
               else f"Free electricity booked for {plan.day:%A}")
    # The sentence counts the DAY, because the span beside it covers the day: a
    # second hour added later once read "One free hour is booked, from 1pm to 3pm".
    parts = [f"{_cap(_plural(total, 'free hour'))} "
             f"{'is' if total == 1 else 'are'} booked for {when}, "
             f"{span_words(slots, tz)}."]
    if plan.booked:
        parts.append(f"The plugin has just added {_plural(hours, 'more hour')} to the "
                     f"{number_words(len(plan.booked))} already booked.")
    parts.append("The battery will fill itself from the grid for nothing then, and the "
                 "overnight top-up that morning will be smaller to leave room for it.")
    if plan.pv_day_kwh is not None and plan.useful_kwh is not None:
        parts.append(f"The forecast is about {_kwh(plan.pv_day_kwh)} of sun that day, so "
                     f"the battery should take about {_kwh(plan.useful_kwh)} of the "
                     f"free power.")
    if plan.forced:
        parts.append(f"It is booked now whatever the weather, because the tokens would "
                     f"otherwise run out of Sundays before the offer ends on "
                     f"{_end_words(scheme_end)}.")
    if plan.tokens is not None and plan.tokens_per_hour > 0:
        spent = hours * plan.tokens_per_hour
        left  = max(0, int(plan.tokens) - spent)
        hours_left = left // plan.tokens_per_hour
        tail = (f"which is {_plural(hours_left, 'more free hour')}, to use by "
                f"{_end_words(scheme_end)}" if hours_left else
                "not enough for another hour")
        # "no" is right before a noun and wrong alone: the last two tokens of the
        # scheme read "leaving no, not enough for another hour" on 30-Oct-2026.
        leaving = f"leaving {number_words(left)}, {tail}" if left else "leaving none"
        parts.append(f"That spends {number_words(spent)} of your "
                     f"{_plural(plan.tokens, 'token')}, {leaving}.")
    return title, " ".join(parts)


def hold_message(plan, tz, today, scheme_end):
    """(title, body) when bookings are open and the plugin is not booking."""
    when = day_words(plan.day, today)
    counts = (f"{_plural(plan.tokens, 'token')}, enough for "
              f"{_plural(plan.hours_held, 'free hour')},")
    later = (f"{_cap(_plural(plan.sundays_after, 'more Sunday'))} "
             f"{'is' if plan.sundays_after == 1 else 'are'} left before the offer ends "
             f"on {_end_words(scheme_end)}.")
    if plan.outcome == HOLD_NO_FORECAST:
        title = f"Waiting for the forecast before booking {plan.day:%A}"
        body = (f"Octopus have opened bookings for {when}, but the solar forecast does "
                f"not reach that far yet. The plugin will decide once it does, looking "
                f"every hour until the slots start. You have {counts} to use by "
                f"{_end_words(scheme_end)}.")
        return title, body
    if plan.booked:
        # A day that already has a booking is NOT being held back: the plugin is
        # only declining to ADD an hour. The plain hold wording read, the hour
        # after a booking, as though that booking had been undone (24-Sep-2026).
        booked = len(plan.booked)
        name  = _cap(when) if when in ("today", "tomorrow") else f"{plan.day:%A}"
        title = f"{name} stays at {_plural(booked, 'free hour')}"
        parts = [f"{_cap(_plural(booked, 'free hour'))} "
                 f"{'is' if booked == 1 else 'are'} already booked for {when}, "
                 f"{span_words(plan.booked, tz)}, and "
                 f"{'it stays' if booked == 1 else 'they stay'} booked."]
        extra = "A second hour" if booked == 1 else "Another hour"
        if plan.best_single_kwh is not None and plan.best_single_kwh >= 1.0:
            parts.append(f"{extra} is not worth a token: the battery could use only "
                         f"about {_kwh(plan.best_single_kwh)} more of it.")
        else:
            parts.append(f"{extra} is not worth a token: the battery would have almost "
                         f"no room left for it.")
        parts.append(f"The plugin is keeping your {counts} for a duller day, and will "
                     f"look again every hour until the slots start.")
        parts.append(later)
        return title, " ".join(parts)
    # Named from the day, not "Sunday": Saturday slots arrive from 1 November 2026.
    name  = when if when in ("today", "tomorrow") else f"{plan.day:%A}"
    title = f"Keeping your free hours for a duller day than {name}"
    parts = [f"Octopus have opened bookings for {when}."]
    if plan.pv_day_kwh is not None:
        parts.append(f"The forecast is about {_kwh(plan.pv_day_kwh)} of sun that day, "
                     f"enough to fill the battery by itself, so a free hour would "
                     f"mostly push the sunshine out to the grid.")
    if plan.best_single_kwh is not None:
        if plan.best_single_kwh < 1.0:
            parts.append("The battery would have almost no room for it.")
        else:
            parts.append(f"The battery could use only about "
                         f"{_kwh(plan.best_single_kwh)} of the best slot.")
    parts.append(f"The plugin is keeping your {counts} for a duller day, and will look "
                 f"again every hour until the slots start.")
    parts.append(later)
    return title, " ".join(parts)


def reminder_message(slots, tz):
    """(title, body) for the morning of a booked day."""
    span = span_words(slots, tz)
    title = f"Free electricity {span} today"
    body = (f"Everything the house uses {span} today is free, up to 16 kWh an hour, "
            f"and the battery will fill itself from the grid then. It is a good time "
            f"to run the washing machine, the tumble dryer and the dishwasher.")
    return title, body


def result_message(free_kwh, slots, tz, credit_rate_p=None, battery_kwh=None):
    """(title, body) once the day's last booked free hour has ended.

    battery_kwh is what the battery stored, from its own charge counter. Without
    it the note says nothing about the battery: the 25-Oct-2026 note claimed
    "most of it into the battery" when the battery took 0.27 of 3.97 kWh.

    credit_rate_p is the price published for the free hour itself, the one the
    credit ledger (free_hour_credits, rate_p) prices the claim at, so this note
    and the ledger give one figure for one event. Until 5.145.1 the note priced
    the same units at the cheap overnight rate: on 1-Nov-2026 it said 11 kWh
    "would have cost about 1.74" while the ledger expected a credit of 2.90.
    None leaves the money out.
    """
    span = span_words(slots, tz) if slots else ""
    one  = len(slots) == 1
    hour = "free hour" if one else "free hours"
    if free_kwh is None:
        return (f"The {hour} {'is' if one else 'are'} over",
                f"The free electricity {span} is over. The plugin could not measure "
                f"how much the house took, so check the Octopus app for the credit.".replace("  ", " "))
    if free_kwh < 0.5:
        return (f"The {hour} banked almost nothing",
                f"The free electricity {span} is over, but the house took only "
                f"{free_kwh:.1f} kWh from the grid in that time.".replace("  ", " "))
    title = f"The {hour} banked {_kwh(free_kwh)}"
    # Beside money the units go to one decimal, so the reader's own sum comes
    # out at the figure shown: "11 kWh ... about 2.90 at 25.6p" did not (11 x
    # 25.6p is 2.82; the hour took 11.3). The money is worked from the unrounded
    # reading and price, as the ledger works it, so it can sit a penny or two
    # from the shown figures multiplied, never more.
    took = f"{_plain(free_kwh)} kWh" if credit_rate_p else _kwh(free_kwh)
    body = (f"The free electricity {span} is over. The house took {took} "
            f"from the grid in that time, and Octopus should credit all of it")
    if credit_rate_p:
        worth = free_kwh * float(credit_rate_p) / 100.0
        body += (f", about {POUND}{worth:.2f} at the {_plain(credit_rate_p)}p a "
                 f"unit it would have cost at that time of day")
    body += "."
    if battery_kwh is not None:
        stored = min(float(battery_kwh), float(free_kwh))
        rest   = float(free_kwh) - stored
        if rest < 0.1:
            body += " The battery stored the lot."
        elif stored >= 0.5 * float(free_kwh):
            body += (f" The battery stored {_plain(stored)} kWh of it and the house used "
                     f"the other {_plain(rest)} kWh as it went.")
        else:
            title = f"The battery stored only {_plain(stored)} kWh of the free {_kwh(free_kwh)}"
            body += (f" The battery stored only {_plain(stored)} kWh of it and the house "
                     f"used the other {_plain(rest)} kWh as it went, so the battery did "
                     f"not fill as planned.")
    return title, body.replace("  ", " ")
