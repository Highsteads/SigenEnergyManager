#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_agile_morning.py
# Description: On Agile, from 6am to 4pm, the rest of today is planned first, and tomorrow
#              waits for its own prices. Until the sun took over (noon at the latest, on
#              a dull day) the plan used to count the whole day's need, what the
#              house had already used included, and could only buy before noon. At
#              11am with 45% in the battery it was 13 kWh short by that sum and 1 kWh
#              short in truth.
#              Prices and hourly sun are made up; the house uses a flat 1 kWh an hour.
# Author:      CliveS & Claude Opus 5.6
# Date:        24-12-2026
# Version:     1.0

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_dull_day_dawn as DD                # noqa: E402
import battery_manager as bm                   # noqa: E402

LONDON = ZoneInfo("Europe/London")
DAY    = "2026-12-21"                          # a Monday, in GMT


def _price(hour):
    """A winter weekday's shape: cheap by night, dear from 4pm to 7pm."""
    if hour < 6:
        return 26.0
    if hour < 12:
        return 35.0
    if hour < 16:
        return 30.0
    if hour < 19:
        return 54.0
    return 36.0 if hour < 21 else 29.0


def _slots(day=DAY, price=_price, first=0, last=23, **changed):
    """That day's half-hours up to 11pm, as (UTC time, pence)."""
    start = datetime.fromisoformat(f"{day} 00:00").replace(tzinfo=LONDON)
    out = []
    for k in range(first * 2, last * 2):
        at = (start.replace(hour=k // 2, minute=30 * (k % 2))).astimezone(timezone.utc)
        out.append((at, changed.get(f"at{k // 2}", price(k // 2))))
    return out


def _snap(when, soc, today=None, slots=None, key=bm.TARIFF_AGILE, **extra):
    today  = DD.DULL if today is None else today
    fields = dict(
        tariff=bm.TariffData(tariff_key=key, today_rate_p=30.0, cheap_start="00:30",
                             cheap_end="05:30", agile_slots=_slots() if slots is None else slots),
        dawn_target_pct=15.0, export_enabled=False, inverter_max_kw=10.0,
        weekday_kwh=24.0, monday_kwh=24.0, saturday_kwh=24.0, sunday_kwh=24.0)
    fields.update(extra)
    return DD._snapshot(when if " " in when else f"{DAY} {when}", today, DD.DULL, soc, **fields)


def _balance(*args, **extra):
    return bm.BatteryManager()._calculate_24h_balance(_snap(*args, **extra))


def _decide(*args, **extra):
    return bm.BatteryManager().evaluate(_snap(*args, **extra))


class TestTheAmountIsForTheRestOfToday(unittest.TestCase):
    """35 kWh battery, 15% kept back, 1 kWh an hour. DULL has 1.24 kWh from 11am on."""

    def test_eleven_oclock_on_a_dull_day(self):
        got = _balance("11:00", 45.0)
        # 13 hours to midnight, less 30% of 35 kWh, less the sun to come
        self.assertAlmostEqual(got.import_kwh, 13.0 - 10.5 - 1.24, places=2)
        self.assertTrue(got.rest_of_today)
        self.assertEqual(got.drawn_before_dawn_kwh, 0.0)

    def test_a_battery_with_enough_for_the_rest_of_today_buys_nothing(self):
        """50% is 12.25 kWh over the reserve, and the sun to come makes it 13.49."""
        self.assertFalse(_balance("11:00", 50.0).import_needed)
        self.assertEqual(_decide("11:00", 50.0).action, bm.ACTION_SELF_CONSUMPTION)

    def test_what_has_been_used_already_does_not_count(self):
        """The measured day: 9 kWh used by 11am, or 2: the rest is the same."""
        for used in (2.0, 9.0):
            got = _balance("11:00", 35.0, home_today_kwh=used, home_today_partial=False)
            self.assertAlmostEqual(got.import_kwh, 13.0 - 7.0 - 1.24, places=2, msg=used)
            self.assertAlmostEqual(got.tomorrow_need_kwh, 13.0, places=1)

    def test_a_busy_evening_is_in_the_rest(self):
        """The rest of the day goes by the profile, not by the clock."""
        profile = [0.25] * 24 + [0.75] * 24                 # 24 kWh, 18 of it after noon
        got = _balance("11:00", 35.0, consumption_profile=profile)
        self.assertAlmostEqual(got.import_kwh, 18.5 - 7.0 - 1.24, places=2)

    def test_the_profile_is_scaled_to_the_days_figure(self):
        """A Monday of 36 kWh on a profile that adds up to 24."""
        got = _balance("11:00", 35.0, weekday_kwh=36.0, monday_kwh=36.0)
        self.assertAlmostEqual(got.import_kwh, 13.0 * 1.5 - 7.0 - 1.24, places=2)

    def test_with_no_profile_it_goes_by_the_clock(self):
        got = _balance("11:00", 35.0, consumption_profile=[])
        self.assertAlmostEqual(got.import_kwh, 13.0 - 7.0 - 1.24, places=2)

    def test_a_battery_under_the_reserve_has_nothing_to_give(self):
        got = _balance("11:00", 10.0)
        self.assertAlmostEqual(got.import_kwh, 13.0 - 1.24, places=2)

    def test_the_charge_is_taken_to_the_level_that_the_rest_of_today_needs(self):
        got = _decide("11:00", 35.0, slots=_slots(at11=20.0))
        self.assertAlmostEqual(got.target_soc_pct, 35.0 + 4.76 / 35.0 * 100 + 2.0, places=1)
        self.assertAlmostEqual(got.import_kwh, 4.76 / 0.94, places=2)

    def test_no_forecast_goes_by_the_weeks_mean(self):
        got = _balance("11:00", 35.0, today={}, forecast_valid=False, recent_pv_mean_kwh=3.0,
                       dawn_times={DAY: datetime(2026, 12, 21, 12, tzinfo=timezone.utc)})
        # a week's mean of 3 kWh, and 7 of the 12 hours from 6am to 6pm to come
        self.assertAlmostEqual(got.import_kwh, 13.0 - 7.0 - 3.0 * 7 / 12, places=2)

    def test_a_forecast_that_cannot_be_believed_is_not_used(self):
        """Yesterday's figures are still there; the week's mean is what counts."""
        got = _balance("11:00", 35.0, today=DD.BRIGHT, forecast_valid=False,
                       recent_pv_mean_kwh=3.0,
                       dawn_times={DAY: datetime(2026, 12, 21, 12, tzinfo=timezone.utc)})
        self.assertAlmostEqual(got.import_kwh, 13.0 - 7.0 - 3.0 * 7 / 12, places=2)

    def test_the_half_hour_in_progress_counts_for_what_is_left_of_it(self):
        """The shortfall falls with the clock. It does not climb and drop back."""
        needs = [_balance(f"11:{m:02d}", 35.0).tomorrow_need_kwh for m in (0, 15, 29, 30, 45)]
        self.assertEqual(needs, [13.0, 12.8, 12.5, 12.5, 12.2])

    def test_what_is_drawn_before_dawn_is_not_added_again(self):
        """20% at 8am is under the reserve by noon; that is in the shortfall already."""
        manager = bm.BatteryManager()
        snap    = _snap("08:00", 20.0)
        balance = manager._calculate_24h_balance(snap)
        self.assertEqual(balance.drawn_before_dawn_kwh, 0.0)
        self.assertAlmostEqual(manager._household_import_target(snap, balance),
                               20.0 + (16.0 - 1.75 - 1.73) / 35.0 * 100 + 2.0, places=1)

    def test_the_power_cut_reserve_is_what_is_kept(self):
        """Off Flux the floor is 1%, and the reserve for a power cut stands above it."""
        got = _balance("11:00", 40.0, reserve_floor_pct=0.0, dawn_target_pct=20.0)
        self.assertAlmostEqual(got.import_kwh, 13.0 - 7.0 - 1.24, places=2)

    def test_nothing_known_buys_nothing(self):
        got = _balance("11:00", 35.0, today={}, forecast_valid=False, recent_pv_mean_kwh=None,
                       dawn_times={DAY: datetime(2026, 12, 21, 12, tzinfo=timezone.utc)})
        self.assertEqual((got.import_kwh, got.import_needed), (0.0, False))


class TestWhenItApplies(unittest.TestCase):

    def test_the_night_is_planned_as_before(self):
        """Until 6am the whole day is bought for, at the night's price."""
        for when in ("02:00", "05:59"):
            got = _balance(when, 45.0)
            self.assertFalse(got.rest_of_today, when)
            self.assertAlmostEqual(got.tomorrow_need_kwh, 24.0, places=1)
        self.assertTrue(_balance("06:00", 45.0).rest_of_today)

    def test_past_dawn_today_still_comes_first_while_it_is_short(self):
        for when in ("12:00", "15:59"):
            got = _balance(when, 16.0)
            self.assertTrue(got.rest_of_today, when)
            self.assertFalse(got.refill_is_today, when)
        self.assertFalse(_balance("16:00", 16.0).rest_of_today)

    def test_past_dawn_with_today_covered_it_plans_for_tomorrow(self):
        got = _balance("12:00", 60.0)
        self.assertFalse(got.rest_of_today)
        self.assertAlmostEqual(got.tomorrow_need_kwh, 24.0, places=1)

    def test_a_plan_past_dawn_starts_at_half_a_unit(self):
        """And a charge queued for tonight does not lower that: see TestTheWholeMorning."""
        soc = 15.0 + (12.0 - 0.86 - 0.2) / 35.0 * 100
        self.assertFalse(_balance("12:00", soc).rest_of_today)
        self.assertFalse(_balance("12:00", soc, import_pending=True).rest_of_today)

    def test_past_dawn_with_nothing_known_of_the_sun_it_is_as_before(self):
        got = _balance("13:00", 16.0, today={}, forecast_valid=False, recent_pv_mean_kwh=None,
                       dawn_times={DAY: datetime(2026, 12, 21, 12, tzinfo=timezone.utc)})
        self.assertFalse(got.rest_of_today)

    def test_a_bright_morning_before_its_dawn_is_the_same(self):
        """BRIGHT's first useful hour is 10am."""
        got = _balance("07:00", 30.0, today=DD.BRIGHT)
        self.assertTrue(got.rest_of_today)
        self.assertAlmostEqual(got.import_kwh, 17.0 - 5.25 - 7.1, places=2)
        self.assertFalse(_balance("10:00", 60.0, today=DD.BRIGHT).rest_of_today)

    def test_no_other_tariff_is_touched(self):
        for key in (bm.TARIFF_FLUX, bm.TARIFF_GO, bm.TARIFF_IGO, bm.TARIFF_IFLUX,
                    bm.TARIFF_TRACKER, bm.TARIFF_FLEXIBLE):
            got = _balance("11:00", 45.0, key=key)
            self.assertFalse(got.rest_of_today, key)
            self.assertAlmostEqual(got.tomorrow_need_kwh, 24.0, places=1, msg=key)
            self.assertGreater(got.import_kwh, 9.0, key)


class TestTheHoursItMayBuyIn(unittest.TestCase):

    def _starts(self, got):
        return got.scheduled_time.astimezone(LONDON).strftime("%H:%M")

    def test_a_cheap_afternoon_hour_is_taken(self):
        got = _decide("08:00", 32.0, slots=_slots(at13=18.0, at14=18.0))
        self.assertEqual(got.action, bm.ACTION_SCHEDULE_IMPORT)
        self.assertEqual(self._starts(got), "13:00")

    def test_it_begins_before_the_evening_peak(self):
        """9pm is the cheapest hour left, and is no use to the rest of today."""
        got = _decide("08:00", 32.0, slots=_slots(at15=25.0, at16=1.0, at21=1.0, at22=1.0))
        self.assertEqual(self._starts(got), "15:30")

    def test_four_oclock_is_by_the_house_clock_in_summer_time(self):
        day = "2026-10-05"
        got = _decide(f"{day} 08:00", 32.0,
                      slots=_slots(day, at15=20.0, at16=1.0, at17=1.0))
        self.assertTrue(got.scheduled_time.astimezone(LONDON).hour == 15, got.reason)

    def test_a_short_reserve_is_still_bought_before_dawn(self):
        """At 20% the battery would be under the 15% kept for a power cut by noon."""
        got = _decide("08:00", 20.0, slots=_slots(at13=1.0, at14=1.0))
        start = got.scheduled_time or _snap("08:00", 20.0).now
        self.assertLess(start.astimezone(LONDON).hour, 12, got.reason)
        self.assertEqual(got.import_purpose, "reserve")
        # and only the reserve: the rest waits for 1p at 1pm
        self.assertLess(got.import_kwh, 3.0)

    def test_one_block_does_for_both_when_it_comes_before_dawn(self):
        got = _decide("08:00", 20.0, slots=_slots(at9=1.0, at10=1.0))
        self.assertEqual(got.import_purpose, "tomorrow")
        self.assertGreater(got.import_kwh, 10.0)

    def test_a_reserve_bigger_than_the_rest_is_bought_whole(self):
        """The sun covers all but 1 kWh of the day, and comes after the battery is low."""
        sunny = {9: 450, 10: 4000, 11: 4500, 12: 4000, 13: 2000, 14: 1050}
        got = _decide("07:00", 15.0, today=sunny, slots=_slots(at7=20.0, at8=20.0, at9=20.0))
        self.assertEqual(got.import_purpose, "reserve")
        self.assertAlmostEqual(got.import_kwh, 3.0 / 0.94, places=1)     # 7am to 10am

    def test_past_dawn_tomorrows_reserve_is_left_for_tonight(self):
        """1.34 kWh short for today, and 5 for the reserve at tomorrow's dawn."""
        got = _decide("12:00", 43.0, slots=_slots(at12=20.0))
        self.assertEqual(got.import_purpose, "tomorrow")
        self.assertAlmostEqual(got.import_kwh, (12.0 - 9.8 - 0.86) / 0.94, places=1)

    def test_with_no_price_before_the_peak_it_holds_and_says_so(self):
        got = _decide("11:00", 32.0, slots=_slots(first=17))
        self.assertEqual(got.action, bm.ACTION_SELF_CONSUMPTION)
        self.assertTrue(got.import_held)
        self.assertTrue(got.import_held_today)
        self.assertIn("before 4pm", got.reason)

    def test_the_night_still_buys_before_dawn(self):
        got = _decide("01:00", 20.0, slots=_slots(at4=10.0, at5=10.0, at13=1.0, at14=1.0))
        self.assertLess(got.scheduled_time.astimezone(LONDON).hour, 6)


class TestThePriceItIsJudgedBy(unittest.TestCase):

    def test_a_small_shortfall_is_judged_by_the_late_evening(self):
        """5 kWh short from 7pm on (36p, then 29p): the peak does not come into it.

        A 32p morning is 34p after the loss: under the whole afternoon and evening's
        mean, over what the last five hours cost.
        """
        slots = _slots(price=lambda h: 32.0 if h < 16 else _price(h))
        got = _decide("11:00", 35.0, slots=slots)
        self.assertEqual(got.action, bm.ACTION_SELF_CONSUMPTION)
        self.assertFalse(got.import_held)
        self.assertIn("for the hours it would spare", got.reason)
        # 4.76 kWh back from midnight: 9pm on at 29p (11pm goes by 10:30), 1.76 at 36p
        self.assertIn(f"{(3 * 29.0 + 1.76 * 36.0) / 4.76:.2f}p", got.reason)

    def test_a_large_shortfall_reaches_the_peak_and_is_bought(self):
        slots = _slots(price=lambda h: 34.0 if h < 16 else _price(h))
        got = _decide("11:00", 16.0, slots=slots)
        self.assertEqual(got.action, bm.ACTION_START_IMPORT)

    def test_hours_already_gone_are_not_spared(self):
        """At 11am a day short from now on is judged by 11am to midnight only."""
        manager = bm.BatteryManager()
        got = manager._agile_spared_rate(_snap("11:00", 15.0), 99.0)
        left = [_price(h) for h in range(11, 23)] + [_price(22)]
        self.assertAlmostEqual(got, sum(left) / len(left), places=6)

    def test_with_no_profile_the_daytime_mean_stands_in(self):
        got = _decide("11:00", 35.0, consumption_profile=[],
                      slots=_slots(price=lambda h: 60.0 if h < 16 else 20.0))
        self.assertIn("daytime average", got.reason)

    def test_a_shortfall_inside_the_unpriced_hour_goes_by_the_nearest(self):
        """11pm has no price until 4pm. 0.9 kWh short went by the whole evening's mean
        and was bought at 37p, where 1.1 kWh was not."""
        slots = _slots(price=lambda h: 37.0 if h < 16 else _price(h))
        for soc in (45.7, 46.0, 43.0):
            got = _decide("11:00", soc, slots=slots)
            self.assertEqual(got.action, bm.ACTION_SELF_CONSUMPTION, soc)
            self.assertIn("vs 29.00p", got.reason)

    def test_a_day_with_no_prices_has_no_spared_rate(self):
        manager = bm.BatteryManager()
        self.assertIsNone(manager._agile_spared_rate(
            _snap("11:00", 35.0, slots=_slots("2026-12-22")), 4.0))

    def test_only_todays_prices_count(self):
        manager = bm.BatteryManager()
        alone = manager._agile_spared_rate(_snap("11:00", 35.0), 4.76)
        both  = manager._agile_spared_rate(
            _snap("11:00", 35.0, slots=_slots() + _slots("2026-12-22", price=lambda h: 1.0)), 4.76)
        self.assertEqual(alone, both)


class TestTomorrowWaitsForItsPrices(unittest.TestCase):

    def test_at_noon_tomorrow_is_not_bought_at_the_afternoon_price(self):
        got = _decide("12:00", 60.0)
        self.assertEqual(got.action, bm.ACTION_SELF_CONSUMPTION)
        self.assertTrue(got.import_waits)
        self.assertFalse(got.import_held)
        self.assertIn("waiting for tomorrow's prices", got.reason)
        self.assertIn("as low as 26.00p", got.reason)

    def test_an_afternoon_as_cheap_as_last_night_is_taken(self):
        got = _decide("12:00", 60.0, slots=_slots(at12=26.0, at13=26.0, at14=26.0))
        self.assertEqual(got.action, bm.ACTION_START_IMPORT)

    def test_a_cheap_late_evening_is_queued_as_before(self):
        got = _decide("12:00", 75.0, slots=_slots(at21=20.0, at22=20.0))
        self.assertEqual(got.action, bm.ACTION_SCHEDULE_IMPORT)
        self.assertGreaterEqual(got.scheduled_time.astimezone(LONDON).hour, 19)
        # dearer than last night's 26p, and still for tonight
        got = _decide("12:00", 75.0, slots=_slots(at20=28.0, at21=28.0, at22=28.0))
        self.assertEqual(got.action, bm.ACTION_SCHEDULE_IMPORT)

    def test_with_no_night_prices_held_there_is_nothing_to_wait_by(self):
        got = _decide("12:00", 60.0, slots=_slots(first=6))
        self.assertFalse(got.import_waits)

    def test_from_four_oclock_it_is_as_before(self):
        slots = _slots() + _slots("2026-12-22")
        got = _decide("16:00", 60.0, slots=slots)
        self.assertEqual(got.action, bm.ACTION_SCHEDULE_IMPORT)


def _walk(first, last, soc, today, slots, tomorrow=None, step=5, **fields):
    """The house through a day: what was bought when, and each change of plan.

    A plain model of the executor: a start charges at 10 kW to its target, a queued
    time that is still the plan when it comes round starts, and anything else drops it.
    """
    prices  = dict(slots)
    now     = datetime.fromisoformat(f"{DAY} {first}").replace(tzinfo=LONDON)
    end     = datetime.fromisoformat(f"{DAY} {last}").replace(tzinfo=LONDON)
    kwh, target, plans, bought = soc / 100 * 35.0, None, [], []
    while now < end:
        extra = dict(fields)
        if tomorrow is not None:
            extra["corrected_tomorrow_kwh"] = sum(tomorrow.values()) / 1000.0
        snap  = _snap(now.strftime("%Y-%m-%d %H:%M"), kwh / 35.0 * 100, today=today, slots=slots,
                      import_pending=bool(target or (plans and plans[-1])), **extra)
        got   = bm.BatteryManager().evaluate(snap)
        if target is None:
            queued = (got.scheduled_time.astimezone(LONDON).strftime("%H:%M")
                      if got.action == bm.ACTION_SCHEDULE_IMPORT else None)
            if got.action == bm.ACTION_START_IMPORT:
                target = got.target_soc_pct / 100 * 35.0
            if not plans or plans[-1] != queued:
                plans.append(queued)
        use  = step / 60.0
        rate = prices.get(now.replace(minute=now.minute // 30 * 30).astimezone(timezone.utc), 30.0)
        if target is not None:
            kwh += 10.0 * use * 0.94
            bought.append((now.strftime("%H:%M"), 11.0 * use, rate))
            if kwh >= target:
                target = None
        else:
            take = min(use, max(0.0, kwh - 5.25))
            kwh -= take
            if use > take:
                bought.append((now.strftime("%H:%M"), use - take, rate))
        now += timedelta(minutes=step)
    return plans, bought


class TestTheWholeMorning(unittest.TestCase):
    """What is queued in the morning has to be there in the afternoon."""

    CHEAP_EVENING = dict(at8=26.0, at9=26.0, at13=25.0, at14=25.0, at21=24.0, at22=24.0)

    def test_the_charge_queued_for_the_afternoon_is_made(self):
        """At noon it was dropped for a cheaper 9pm, and the house then paid the peak."""
        plans, bought = _walk("08:00", "23:00", 32.0, DD.DULL, _slots(**self.CHEAP_EVENING),
                              tomorrow=DD.BRIGHT)
        self.assertIn("13:00", plans)
        self.assertTrue([1 for at, kwh, _ in bought if at.startswith("13") and kwh > 0.5])
        self.assertLess(sum(kwh for at, kwh, _ in bought if "16:00" <= at < "19:00"), 0.5)

    def test_nor_is_it_dropped_as_a_bright_day_gets_going(self):
        """BRIGHT's dawn is 10am, and a morning at 20% is short with its 7 kWh of sun."""
        slots = _slots(at13=20.0, at14=20.0)
        plans, bought = _walk("07:00", "16:00", 21.0, DD.BRIGHT, slots, tomorrow=DD.BRIGHT)
        self.assertTrue([1 for at, kwh, _ in bought if "13:00" <= at < "15:00" and kwh > 0.5], plans)

    def test_the_two_plans_do_not_take_turns_past_dawn(self):
        """After a 1pm charge today was level, and tonight's was queued and dropped each
        minute until 4pm: 55 times."""
        for soc in (10.0, 16.0, 20.0, 24.0):
            plans, _ = _walk("13:00", "16:00", soc, DD.DULL, _slots(), step=1)
            self.assertLessEqual(len(plans), 4, (soc, plans))

    def test_a_half_hour_nearly_over_is_priced_for_what_is_left_of_it(self):
        """At 3:58pm two minutes at 22p do not make a charge at 54p cheap."""
        slots = _slots(price=lambda h: 22.0 if h < 16 else 54.0 if h < 19 else 36.0)
        self.assertNotEqual(_decide("15:58", 20.0, slots=slots).action, bm.ACTION_START_IMPORT)
        self.assertEqual(_decide("15:10", 20.0, slots=slots).action, bm.ACTION_START_IMPORT)

    def test_the_plan_does_not_go_on_and_off(self):
        for soc in (24.0, 28.0, 32.0, 36.0, 40.0, 44.0):
            plans, _ = _walk("08:00", "12:00", soc, DD.DULL, _slots(**self.CHEAP_EVENING))
            self.assertLessEqual(len(plans), 3, (soc, plans))


class TestTheWords(unittest.TestCase):

    def test_it_says_the_rest_of_today(self):
        self.assertIn("The rest of today at risk", _decide("08:00", 32.0).reason)
        enough = _decide("11:00", 60.0)
        self.assertIn("the rest of today: 17.0 kWh avail, need 13.0 kWh", enough.reason)


if __name__ == "__main__":
    unittest.main()
