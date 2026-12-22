#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_forward_plan.py
# Description: The plan ahead (5.152.0): every half hour decided by the planner the
#              supervisor acts on, the energy carried as that planner carries it,
#              the words a person reads, and how the plugin publishes it.
# Author:      CliveS & Claude Fable 5.2 (1.0); Claude Opus 5.6 (1.1)
# Date:        22-12-2026 12:30
# Version:     1.1
#
# The inputs are test_flux_strategy's own fixtures: made-up prices in the shape of a
# published Flux day, a flat house and a block of sun. Nothing here is a reading.

import json
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import test_halfhourly_api  # noqa: F401  (installs the indigo stub and imports plugin)
import _tmpdirs
import flux_strategy as fs
import forward_plan as fp
import plugin
import test_flux_strategy as FS
import test_web_dashboard as WD
import web_dashboard

LONDON = FS.LONDON
DAY    = (2026, 9, 16)


def _inputs(hhmm, soc=50.0, pv_kwh=20.0, **over):
    d = datetime(*DAY, tzinfo=LONDON).date()
    over.setdefault("pv", FS._pv(d, pv_kwh))
    over.setdefault("site", FS._site(reserve_pct=15.0))
    return FS._inputs(hhmm, soc_pct=soc, day=DAY, **over)


class TestOnePlanner(unittest.TestCase):

    def test_the_first_half_hour_is_the_decision_the_supervisor_makes(self):
        for hhmm, soc in (((1, 40), 30.0), ((2, 10), 30.0), ((10, 10), 60.0),
                          ((16, 5), 95.0), ((16, 5), 16.0), ((21, 0), 40.0)):
            inputs = _inputs(hhmm, soc)
            plan = fp.build(inputs)
            decision = fs.plan(inputs)
            self.assertEqual(plan.slots[0].action, fp._MODE_ACTION[decision.mode], hhmm)
            self.assertEqual(plan.slots[0].reason, decision.reason, hhmm)

    def test_every_later_half_hour_is_what_the_planner_says_then(self):
        """Replay the plan: at each slot, the planner asked afresh with the clock
        and battery level the plan had reached gives the action the plan shows."""
        inputs = _inputs((1, 40), 30.0)
        plan = fp.build(inputs, 26)
        self.assertGreater(len(plan.slots), 40)
        for slot in plan.slots[1:]:
            again = fs.plan(replace(
                inputs, now=slot.start, soc_pct=slot.soc_start_pct,
                flows=FS._flows(), telemetry_age_s=0.0, flows_age_s=0.0))
            self.assertEqual(slot.action, fp._MODE_ACTION[again.mode], slot.start)

    def test_the_planner_is_called_and_nothing_else_decides(self):
        inputs = _inputs((10, 10), 60.0)
        with patch.object(fp.fs, "plan", wraps=fs.plan) as planner:
            plan = fp.build(inputs, 6)
        self.assertEqual(planner.call_count, len(plan.slots))

    def test_a_planner_that_defers_now_means_no_plan_and_says_why(self):
        plan = fp.build(_inputs((10, 10), 60.0, enabled=False))
        self.assertFalse(plan.available)
        self.assertEqual(plan.stopped, "the Flux strategy is switched off")
        plan = fp.build(_inputs((10, 10), None))
        self.assertIn("state of charge is unknown", plan.stopped)

    def test_a_planner_that_defers_later_stops_the_plan_there(self):
        d = datetime(*DAY, tzinfo=LONDON).date()
        plan = fp.build(_inputs((21, 0), 40.0, pv=FS._pv(d, 5.0, days=2)), 36)
        self.assertTrue(plan.available)
        self.assertIn("solar forecast", plan.stopped)
        self.assertLess(plan.slots[-1].end - plan.made_at, timedelta(hours=36))

    def test_it_never_raises(self):
        for bad in (None, object(), "inputs"):
            plan = fp.build(bad)
            self.assertFalse(plan.available)
            self.assertIn("could not be worked out", plan.stopped)

    def test_a_sale_that_reached_its_end_is_remembered_for_the_rest_of_the_peak(self):
        """The supervisor records when a sale tails off and tells the planner, so a
        few minutes of house load do not restart it. The plan must do the same."""
        inputs = _inputs((16, 0), 60.0)
        calls = self._spied(inputs, 4)
        tails = [n for n, (_now, _paused, _mode, tail) in enumerate(calls) if tail]
        self.assertTrue(tails, "the fixture must reach the end of a sale")
        first = tails[0]
        self.assertIsNone(calls[first][1])
        self.assertEqual(calls[first + 1][1], calls[first][0])
        for _now, paused, _mode, _tail in calls[first + 1:]:
            self.assertIsNotNone(paused)

    def _spied(self, inputs, hours, **kwargs):
        calls = []
        real = fs.plan

        def spy(i):
            decision = real(i)
            calls.append((i.now, i.sale_paused_at, decision.mode, decision.sale_tail))
            return decision
        with patch.object(fp.fs, "plan", side_effect=spy):
            fp.build(inputs, hours, **kwargs)
        return calls

    def test_a_sale_running_again_is_no_longer_a_stopped_sale(self):
        """The supervisor forgets the stop once a sale is back on the inverter.
        Left set, the restart bar would apply to a sale that had restarted."""
        stopped_at = datetime(*DAY, 16, 10, tzinfo=LONDON)
        calls = self._spied(_inputs((16, 30), 95.0, sale_paused_at=stopped_at), 2)
        self.assertEqual(calls[0][1], stopped_at)
        self.assertEqual(calls[0][2], fs.MODE_EXPORT)
        self.assertIsNone(calls[1][1])

    def test_the_slots_after_the_first_see_the_days_after_tomorrow(self):
        """The supervisor's forecast ends with tomorrow. Asked about 2am tomorrow
        the planner looks a day beyond that, so on that forecast alone every plan
        made after 2am stopped at 2am tomorrow and never showed the charge."""
        d = datetime(*DAY, tzinfo=LONDON).date()
        for hhmm in ((4, 0), (10, 10), (16, 5), (21, 0)):
            inputs = _inputs(hhmm, 50.0, pv=FS._pv(d, 20.0, days=2))
            short = fp.build(inputs, 24)
            self.assertIn("solar forecast", short.stopped, hhmm)
            whole = fp.build(inputs, 24, later_pv=FS._pv(d, 20.0, days=5))
            self.assertEqual(whole.stopped, "", hhmm)
            self.assertEqual(whole.slots[-1].end, inputs.now + timedelta(hours=24), hhmm)
            self.assertIn(fp.ACTION_CHARGE, {s.action for s in whole.slots}, hhmm)

    def test_the_first_decision_is_still_made_on_the_supervisors_own_forecast(self):
        d = datetime(*DAY, tzinfo=LONDON).date()
        inputs = _inputs((10, 10), 60.0, pv=FS._pv(d, 20.0, days=2))
        later  = FS._pv(d, 20.0, days=5)
        seen = []
        real = fs.plan

        def spy(i):
            seen.append(i.pv)
            return real(i)
        with patch.object(fp.fs, "plan", side_effect=spy):
            fp.build(inputs, 6, later_pv=later)
        self.assertIs(seen[0], inputs.pv)
        self.assertTrue(all(pv is later for pv in seen[1:]))
        self.assertGreater(len(seen), 5)

    def test_a_day_rate_top_up_is_not_carried_into_tomorrow(self):
        inputs = _inputs((15, 30), 90.0, day_rate_import_today=True)
        seen = []
        real = fs.plan

        def spy(i):
            seen.append((i.now, i.day_rate_import_today))
            return real(i)
        with patch.object(fp.fs, "plan", side_effect=spy):
            fp.build(inputs, 30)
        today = inputs.now.astimezone(LONDON).date()
        for now, flag in seen:
            self.assertEqual(flag, now.astimezone(LONDON).date() == today, now)


class TestThePlanRunsOnTodaysPrices(unittest.TestCase):
    """5.154.2. Octopus sends the next day's Flux prices late in the morning. Until
    then the plan goes on with today's; the decision for now never does."""

    PUBLISHED_TO = datetime(2026, 9, 17, 2, 0, tzinfo=LONDON).astimezone(timezone.utc)

    def _pv(self):
        return FS._pv(datetime(*DAY, tzinfo=LONDON).date(), 20.0, days=5)

    def _short(self, hhmm, soc=50.0, **over):
        """The inputs before tomorrow's prices are out: covered to 2am tomorrow."""
        inputs = _inputs(hhmm, soc, **over)
        return replace(inputs, bands=replace(inputs.bands, covers_until=self.PUBLISHED_TO))

    def test_it_no_longer_ends_where_the_published_prices_do(self):
        for hhmm in ((5, 10), (6, 45), (8, 31), (10, 10), (15, 30)):
            inputs = self._short(hhmm)
            plan = fp.build(inputs, 24, later_pv=self._pv())
            self.assertEqual(plan.stopped, "", hhmm)
            self.assertEqual(plan.slots[-1].end, inputs.now + timedelta(hours=24), hhmm)
            self.assertEqual(plan.assumed_from, self.PUBLISHED_TO, hhmm)
            self.assertIn(fp.ACTION_CHARGE, {s.action for s in plan.slots
                                             if s.start >= self.PUBLISHED_TO}, hhmm)

    def test_it_is_the_plan_the_same_prices_give_once_they_are_out(self):
        for hhmm, soc in (((8, 31), 88.0), ((10, 10), 60.0), ((15, 30), 95.0), ((21, 0), 40.0)):
            before = fp.build(self._short(hhmm, soc), 24, later_pv=self._pv())
            after  = fp.build(_inputs(hhmm, soc), 24, later_pv=self._pv())
            self.assertGreater(len(before.slots), 40)
            self.assertEqual(before.slots, after.slots, hhmm)
            self.assertIsNone(after.assumed_from, hhmm)

    def test_the_decision_for_now_sees_only_what_octopus_has_published(self):
        inputs, seen, real = self._short((10, 10), 60.0), [], fs.plan

        def spy(i):
            seen.append(i.bands)
            return real(i)
        with patch.object(fp.fs, "plan", side_effect=spy):
            fp.build(inputs, 24, later_pv=self._pv())
        self.assertIs(seen[0], inputs.bands)
        self.assertEqual(seen[0].covers_until, self.PUBLISHED_TO)
        self.assertGreater(len(seen), 40)
        for bands in seen[1:]:                  # the same six prices, further on
            self.assertGreater(bands.covers_until, inputs.now + timedelta(hours=24))
            self.assertEqual(replace(bands, covers_until=self.PUBLISHED_TO), inputs.bands)

    def test_the_supervisor_still_waits_for_the_real_prices(self):
        """The planner itself is unchanged: past the published prices it refuses."""
        late = replace(self._short((10, 10)), now=self.PUBLISHED_TO)
        decision = fs.plan(late)
        self.assertTrue(decision.deferred)
        self.assertIn("do not reach the present moment", decision.reason)

    def test_with_no_price_for_now_there_is_no_plan(self):
        inputs = _inputs((10, 10))
        run_out = replace(inputs, bands=replace(inputs.bands, covers_until=inputs.now))
        for case, words in ((run_out, "do not reach the present moment"),
                            (replace(inputs, bands=None, bands_problem="no Flux prices yet"),
                             "no Flux prices yet")):
            plan = fp.build(case, 24, later_pv=self._pv())
            self.assertFalse(plan.available)
            self.assertIn(words, plan.stopped)
            self.assertIsNone(plan.assumed_from)

    def test_a_plan_inside_the_published_prices_assumes_nothing(self):
        plan = fp.build(self._short((0, 10)), 24, later_pv=self._pv())   # ends 12:10am
        self.assertEqual(plan.stopped, "")
        self.assertIsNone(plan.assumed_from)
        stops = fp.build(self._short((10, 10), pv=FS._pv(datetime(*DAY).date(), 20.0, days=1)), 24)
        self.assertIn("solar forecast", stops.stopped)
        self.assertLessEqual(stops.slots[-1].end, self.PUBLISHED_TO)
        self.assertIsNone(stops.assumed_from)

    def test_one_that_runs_on_and_then_stops_for_something_else_says_both(self):
        """Prices to midnight, as on 1 October, and a forecast that ends before the charge."""
        midnight = datetime(2026, 9, 17, tzinfo=LONDON).astimezone(timezone.utc)
        inputs   = _inputs((10, 10))
        inputs   = replace(inputs, bands=replace(inputs.bands, covers_until=midnight))
        plan = fp.build(inputs, 24, later_pv=FS._pv(datetime(*DAY).date(), 20.0, days=1))
        self.assertIn("solar forecast", plan.stopped)
        self.assertEqual(plan.slots[-1].end, midnight + timedelta(hours=2))
        self.assertEqual(plan.assumed_from, midnight)
        words = fp.to_dict(plan, LONDON)["sentences"]
        self.assertTrue(any("have come from Octopus" in line for line in words))
        self.assertTrue(any("The plan stops" in line for line in words))

    def test_it_says_so_in_words_and_in_the_data(self):
        said = "No prices have come from Octopus beyond 2am tomorrow yet, so from then on the plan uses today's."
        plan = fp.build(self._short((10, 10)), 24, later_pv=self._pv())
        data = json.loads(json.dumps(fp.to_dict(plan, LONDON)))
        self.assertEqual(data["sentences"].count(said), 1)
        self.assertTrue(said.isascii())
        self.assertEqual(data["pricesAssumedFrom"], "2026-09-17T01:00:00Z")
        self.assertFalse(any("The plan stops" in line for line in data["sentences"]))
        whole = fp.to_dict(fp.build(_inputs((10, 10)), 24, later_pv=self._pv()), LONDON)
        self.assertIsNone(whole["pricesAssumedFrom"])
        self.assertFalse(any("have come from Octopus" in line for line in whole["sentences"]))
        none = fp.to_dict(fp.Plan(made_at=plan.made_at, stopped="x"), LONDON)
        self.assertIsNone(none["pricesAssumedFrom"])

    def test_the_next_sunrise_is_answered_all_morning(self):
        """What the page asks: at 10:10am, how full at the next sunrise?"""
        plan = fp.build(self._short((10, 10), 60.0), 24, later_pv=self._pv())
        data = dict(fp.to_dict(plan, LONDON), heldBecause="")
        now  = plan.made_at + timedelta(minutes=2)
        sunrise = datetime(2026, 9, 17, 6, 47, tzinfo=LONDON).astimezone(timezone.utc)
        found = fp.at_sunrise(data, now, sunrise)
        slot  = next(s for s in plan.slots if s.start <= sunrise <= s.end)
        self.assertTrue(found["after_charge"])
        self.assertTrue(found["viable"])
        self.assertLessEqual(slot.soc_end_pct, found["soc_pct"])
        self.assertLessEqual(found["soc_pct"], slot.soc_start_pct)

    def test_a_floor_lifted_for_a_while_is_not_the_battery_s_own_reserve(self):
        """After a power cut, and in a storm, the plan keeps 50% back."""
        sunrise = datetime(2026, 9, 17, 6, 47, tzinfo=LONDON).astimezone(timezone.utc)
        for lifted, floor in ((50.0, 50.0), (0.0, 15.0)):
            plan = fp.build(_inputs((19, 30), 60.0, site=FS._site(reserve_pct=15.0, policy_floor_pct=lifted)),
                            24, later_pv=self._pv())
            data = dict(fp.to_dict(plan, LONDON), heldBecause="")
            self.assertEqual((data["reservePct"], data["ownReservePct"]), (floor, 15.0))
            if lifted:                                   # the evening does come down to it
                self.assertEqual(min(s["socEndPct"] for s in data["slots"]), 50.0)
            self.assertTrue(fp.at_sunrise(data, plan.made_at, sunrise)["viable"], lifted)

    def test_a_sunrise_just_past_the_end_takes_the_last_level(self):
        """From late June each sunrise is a minute or two over 24 hours after the last."""
        plan = fp.build(self._short((6, 45), 50.0), 24, later_pv=self._pv())
        data = dict(fp.to_dict(plan, LONDON), heldBecause="")
        now, end = plan.made_at + timedelta(minutes=3), plan.slots[-1].end
        for minutes in (0, 2, 9):
            found = fp.at_sunrise(data, now, end + timedelta(minutes=minutes))
            self.assertEqual(found["soc_pct"], plan.slots[-1].soc_end_pct, minutes)
            self.assertTrue(found["after_charge"], minutes)
            self.assertTrue(found["viable"], minutes)
        self.assertIsNone(fp.at_sunrise(data, now, end + timedelta(minutes=10)))
        low = dict(data, ownReservePct=99.9)
        self.assertFalse(fp.at_sunrise(low, now, end + timedelta(minutes=2))["viable"])
        self.assertIsNone(fp.at_sunrise(dict(data, slots=[]), now, end))


class TestTheSlots(unittest.TestCase):

    def test_slots_join_up_and_sit_on_the_half_hours(self):
        inputs = _inputs((10, 10), 60.0)
        plan = fp.build(inputs, 24)
        self.assertEqual(plan.slots[0].start, inputs.now)
        self.assertEqual(plan.slots[-1].end, inputs.now + timedelta(hours=24))
        for a, b in zip(plan.slots, plan.slots[1:]):
            self.assertEqual(a.end, b.start)
            self.assertEqual(a.soc_end_pct, b.soc_start_pct)
            self.assertIn(b.start.minute, (0, 30))
        self.assertEqual(plan.slots[0].end.minute, 30)

    def test_the_horizon_is_bounded(self):
        inputs = _inputs((10, 10), 60.0)
        self.assertLessEqual(fp.build(inputs, 500).slots[-1].end - inputs.now,
                             timedelta(hours=fp.MAX_HOURS))
        self.assertEqual(fp.build(inputs, 0).slots[-1].end - inputs.now,
                         timedelta(hours=1))

    def test_between_decisions_the_energy_moves_as_the_planner_walks_it(self):
        """Outside the windows, with the floor not reached, the plan's battery
        level is flux_strategy.simulate()'s to the kWh."""
        inputs = _inputs((5, 30), 70.0)
        plan = fp.build(inputs, 10)                      # 05:30 to 15:30, no window
        self.assertEqual({s.action for s in plan.slots}, {fp.ACTION_SELF})
        start_kwh = inputs.site.capacity_kwh * 0.70
        end_kwh, low_kwh, _unmet, _high = fs.simulate(
            inputs, start_kwh, inputs.now, inputs.now + timedelta(hours=10))
        self.assertGreater(low_kwh, inputs.site.capacity_kwh * 0.15)
        self.assertAlmostEqual(plan.slots[-1].soc_end_pct,
                               end_kwh / inputs.site.capacity_kwh * 100.0, delta=0.11)

    def test_the_battery_stops_serving_the_house_at_the_reserve(self):
        d = datetime(*DAY, tzinfo=LONDON).date()
        plan = fp.build(_inputs((19, 30), 17.0, pv=FS._pv(d, 0.0)), 6)
        self.assertGreaterEqual(min(s.soc_end_pct for s in plan.slots), 14.9)
        self.assertGreater(sum(s.import_kwh for s in plan.slots), 1.0)

    def test_every_slot_balances(self):
        """Sun plus bought equals house plus sold plus what went into the battery,
        within what the battery loses on the way in and out."""
        for hhmm, soc in (((1, 40), 30.0), ((10, 10), 60.0), ((15, 50), 95.0)):
            plan = fp.build(_inputs(hhmm, soc), 26)
            for s in plan.slots:
                gap = (s.pv_kwh + s.import_kwh) - (s.house_kwh + s.export_kwh) - s.battery_kwh
                self.assertGreaterEqual(gap, -0.01, s)       # never energy from nowhere
                self.assertLessEqual(gap, 0.04 * (abs(s.battery_kwh) + 0.3) + 0.02, s)
                self.assertGreaterEqual(s.import_kwh, 0.0)
                self.assertGreaterEqual(s.export_kwh, 0.0)
                self.assertTrue(0.0 <= s.soc_end_pct <= 100.0)

    def test_the_night_charge_reaches_the_level_the_planner_named(self):
        inputs = _inputs((2, 0), 30.0)
        target = fs.plan(inputs).charge_cutoff_pct
        plan = fp.build(inputs, 4)
        charging = [s for s in plan.slots if s.action == fp.ACTION_CHARGE]
        self.assertTrue(charging)
        self.assertAlmostEqual(max(s.soc_end_pct for s in charging), target, delta=1.5)
        self.assertGreater(sum(s.import_kwh for s in charging), 5.0)

    def test_the_sale_stops_at_the_level_the_planner_holds_back(self):
        inputs = _inputs((16, 0), 60.0)
        first = fs.plan(inputs)
        self.assertEqual(first.mode, fs.MODE_EXPORT)
        plan = fp.build(inputs, 3)
        selling = [s for s in plan.slots if s.action == fp.ACTION_SELL]
        self.assertGreater(sum(s.export_kwh for s in selling), 5.0)
        self.assertLess(len(selling), 6)                     # it ran out before 7pm
        self.assertGreaterEqual(min(s.soc_end_pct for s in plan.slots),
                                first.household_floor_pct - 0.1)
        for s in selling:                                    # nothing charges in a sale
            self.assertLessEqual(s.battery_kwh, 0.0)

    def test_a_sale_moves_no_more_than_the_export_limit(self):
        """The inverter holds the meter at the site's limit however hard the
        battery is asked to discharge. A full battery sells 4 kW for three hours,
        12 kWh, and is not empty at 7pm."""
        inputs = _inputs((16, 0), 95.0)
        self.assertEqual(inputs.site.export_limit_w, 4000)
        self.assertGreater(fs.plan(inputs).discharge_limit_w, 4000)
        plan = fp.build(inputs, 3)
        self.assertEqual({s.action for s in plan.slots}, {fp.ACTION_SELL})
        for s in plan.slots:
            self.assertLessEqual(s.export_kwh, 2.0 + 1e-6, s)
        self.assertAlmostEqual(sum(s.export_kwh for s in plan.slots), 12.0, delta=0.01)
        self.assertGreater(plan.slots[-1].soc_end_pct, 50.0)

    def test_sun_the_limit_cannot_take_is_not_counted_as_sold(self):
        d = datetime(*DAY, tzinfo=LONDON).date()
        plan = fp.build(_inputs((9, 0), 99.0, pv=FS._pv(d, 70.0)), 6)
        for s in plan.slots[1:]:
            self.assertGreater(s.pv_kwh, 3.0)
            self.assertLessEqual(s.export_kwh, 2.0 + 1e-6, s)
            self.assertLessEqual(s.soc_end_pct, 100.0)

    def test_spare_sun_through_the_rest_of_the_peak_is_held_to_the_limit_too(self):
        """Running the house through the peak the battery takes no charge, so all
        the spare sun goes to the grid, and the limit holds that as well."""
        inputs = _inputs((17, 0), 20.0)
        decision = replace(fs.plan(inputs), mode=fs.MODE_SUPPLY_HOUSE)
        site = inputs.site
        start = site.capacity_kwh * 0.5
        energy, imported, exported, for_event = fp._slot_energy(
            site, decision, start, 0.5, house=0.25, pv=3.0, event=0.0, free=False)
        self.assertAlmostEqual(exported, 2.0, places=6)      # 4 kW for half an hour
        self.assertEqual((energy, imported, for_event), (start, 0.0, 0.0))
        _e, _i, small, _f = fp._slot_energy(
            site, decision, start, 0.5, house=0.25, pv=1.0, event=0.0, free=False)
        self.assertAlmostEqual(small, 0.75, places=6)

    def test_a_later_stop_speaks_of_that_time_not_the_present(self):
        real = fs.plan
        count = []

        def stops_later(i):
            count.append(1)
            decision = real(i)
            if len(count) < 4:
                return decision
            return replace(decision, mode=fs.MODE_DEFER,
                           reason="the published Flux rates do not reach the present moment")
        with patch.object(fp.fs, "plan", side_effect=stops_later):
            plan = fp.build(_inputs((10, 10), 60.0), 6)
        self.assertEqual(len(plan.slots), 3)
        self.assertIn("that time", plan.stopped)
        self.assertNotIn("present moment", plan.stopped)

    def test_the_spare_sun_in_a_sale_counts_against_the_limit(self):
        d = datetime(*DAY, tzinfo=LONDON).date()
        sunny = FS._pv(d, 60.0, first_hour=8, last_hour=18)          # 6 kW until 6pm
        plan = fp.build(_inputs((16, 0), 95.0, pv=sunny), 2)
        for s in plan.slots:
            self.assertEqual(s.action, fp.ACTION_SELL)
            self.assertLessEqual(s.export_kwh, 2.0 + 1e-6, s)
            # The sun alone fills the limit, so the battery gives nothing.
            self.assertAlmostEqual(s.battery_kwh, 0.0, delta=0.01)
        dull = fp.build(_inputs((16, 0), 95.0, pv=FS._pv(d, 0.0)), 2)
        self.assertGreater(plan.slots[-1].soc_end_pct, dull.slots[-1].soc_end_pct + 5.0)

    def test_a_promised_export_is_sold_in_its_own_slot(self):
        event = FS._axle(DAY, 20, 21, kw=3.0)
        plan = fp.build(_inputs((19, 30), 80.0, commitments=(event,)), 3)
        in_event = [s for s in plan.slots
                    if s.start >= event.start and s.end <= event.end]
        self.assertAlmostEqual(sum(s.export_kwh for s in in_event), 3.0, delta=0.05)
        self.assertAlmostEqual(sum(s.event_kwh for s in plan.slots), 3.0, delta=0.05)
        text = " ".join(fp.sentences(plan, LONDON))
        self.assertIn("about 3 kWh goes to the grid for a grid event", text)
        self.assertNotIn("spare sun", text)                  # there is no sun at 8pm


class TestThePlanInWords(unittest.TestCase):

    def _lines(self, hhmm=(1, 40), soc=30.0, hours=24, **over):
        return fp.sentences(fp.build(_inputs(hhmm, soc, **over), hours), LONDON)

    def test_sentences_are_plain_ascii_and_end_properly(self):
        for hhmm, soc in (((1, 40), 30.0), ((10, 10), 60.0), ((16, 5), 95.0), ((21, 0), 40.0)):
            for line in self._lines(hhmm, soc, 30):
                self.assertTrue(line.isascii(), line)
                self.assertTrue(line.endswith("."), line)
                for mark in ("|", "=", "->", "None", "  "):
                    self.assertNotIn(mark, line)
                self.assertNotRegex(line, r"\d:\d\d(?![ap]m)")    # "2am", never "02:00"
                self.assertNotRegex(line, r"\d\.\d\d")           # no pennies of a kWh

    def test_internal_names_never_reach_the_reader(self):
        text = " ".join(self._lines((1, 40), 30.0, 30))
        for word in ("supply_house", "solar ", "defer", "MODE_", "EMS", "soc"):
            self.assertNotIn(word, text)

    def test_the_night_charge_and_the_peak_sale_are_both_told(self):
        text = " ".join(self._lines((1, 40), 30.0, 24))
        self.assertIn("From 2am to 5am: charging from the grid at the cheap rate.", text)
        self.assertIn("From 4pm to", text)
        self.assertIn("selling to the grid at the peak price", text)
        self.assertIn("against a reserve of 15%", text)
        self.assertIn("This plan leaves out three things.", text)

    def test_an_amount_too_small_to_name_is_nothing(self):
        d = datetime(*DAY, tzinfo=LONDON).date()
        text = " ".join(self._lines((21, 0), 60.0, 4, pv=FS._pv(d, 0.0)))
        self.assertIn("no sun is forecast, nothing comes from the grid and nothing "
                      "goes to it.", text)
        self.assertNotIn("0.0 kWh", text)
        self.assertNotIn("about nothing", text)

    def test_a_figure_and_its_total_round_the_same_way(self):
        self.assertEqual(fp._kwh(12.52), "13 kWh")
        self.assertEqual(fp._kwh(12.5), "13 kWh")
        self.assertEqual(fp._kwh(12.44), "12 kWh")
        self.assertEqual(fp._kwh(12.46), "12 kWh")           # rounded once, not twice
        self.assertEqual(fp._kwh(2.46), "2 kWh")
        self.assertEqual(fp._kwh(1.96), "2 kWh")
        self.assertEqual(fp._kwh(1.94), "1.9 kWh")
        self.assertEqual(fp._kwh(0.44), "0.4 kWh")
        self.assertEqual(fp._about(0.04), "nothing")
        self.assertEqual(fp._about(6.0), "about 6 kWh")
        plan = fp.build(_inputs((16, 0), 95.0), 4)
        text = " ".join(fp.sentences(plan, LONDON))
        self.assertIn("selling about 12 kWh", text)
        self.assertIn("about 12 kWh goes to it", text)

    def test_the_level_now_counts_as_the_highest_and_the_lowest(self):
        falling = " ".join(self._lines((16, 0), 95.0, 4))
        self.assertIn("it is at its highest now, at 95%", falling)
        self.assertIn("It falls all the way through this plan, to 54% at the end", falling)
        d = datetime(*DAY, tzinfo=LONDON).date()
        rising = " ".join(self._lines((9, 0), 50.0, 5, pv=FS._pv(d, 40.0)))
        self.assertIn("It is lowest now, at 50%", rising)

    def test_a_stretch_inside_tomorrow_names_the_day_once(self):
        text = " ".join(self._lines((10, 10), 60.0, 24))
        self.assertIn("From 2am to 5am tomorrow:", text)
        self.assertNotIn("tomorrow to 5am tomorrow", text)

    def test_no_plan_is_one_sentence_with_the_reason(self):
        lines = self._lines(enabled=False)
        self.assertEqual(lines, ["There is no plan at the moment: the Flux strategy "
                                 "is switched off."])

    def test_a_plan_that_stops_early_says_so(self):
        d = datetime(*DAY, tzinfo=LONDON).date()
        lines = self._lines((21, 0), 40.0, 36, pv=FS._pv(d, 5.0, days=2))
        self.assertTrue(any(line.startswith("The plan stops at ") for line in lines))

    def test_times_as_a_person_says_them(self):
        made = datetime(2026, 9, 16, 9, 0, tzinfo=timezone.utc)

        def at(day, hour, minute=0):
            return datetime(2026, 9, day, hour, minute, tzinfo=LONDON)
        self.assertEqual(fp.spoken_time(at(16, 2), LONDON), "2am")
        self.assertEqual(fp.spoken_time(at(16, 16, 30), LONDON), "4:30pm")
        self.assertEqual(fp.spoken_time(at(16, 12), LONDON), "12 noon")
        self.assertEqual(fp.spoken_time(at(16, 0), LONDON), "midnight")
        self.assertEqual(fp.spoken_time(at(16, 12, 30), LONDON), "12:30pm")
        self.assertEqual(fp.spoken_time(at(16, 0, 30), LONDON), "12:30am")
        self.assertEqual(fp.spoken_time(at(17, 2), LONDON, made), "2am tomorrow")
        self.assertEqual(fp.spoken_time(at(17, 0), LONDON, made), "midnight tonight")
        self.assertEqual(fp.spoken_time(at(17, 0, 30), LONDON, made), "12:30am tomorrow")
        self.assertEqual(fp.spoken_time(at(18, 2), LONDON, made), "2am on Friday")
        self.assertEqual(fp.spoken_time(at(16, 19), LONDON, made), "7pm")

    def test_lists_join_with_and(self):
        self.assertEqual(fp._join(["a"]), "a")
        self.assertEqual(fp._join(["a", "b"]), "a and b")
        self.assertEqual(fp._join(["a", "b", "c"]), "a, b and c")
        self.assertEqual(fp._join([]), "")

    def test_the_headline_is_one_ascii_sentence_pair(self):
        head = fp.headline(fp.build(_inputs((10, 10), 60.0)), LONDON)
        self.assertEqual(head, "Running the house on its own until 4pm, then selling "
                               "to the grid at the peak price. Lowest 22% at about "
                               "2am tomorrow.")
        self.assertEqual(fp.headline(fp.build(_inputs((16, 0), 95.0), 4), LONDON),
                         "Selling to the grid at the peak price until 7pm, then running "
                         "the house on its own. Still falling when the plan ends, at 54%.")
        self.assertTrue(head.isascii())
        self.assertTrue(fp.headline(fp.build(_inputs((1, 40), 30.0, enabled=False)),
                                    LONDON).startswith("No plan: "))


class TestThePlanAsData(unittest.TestCase):

    def test_it_is_json_and_carries_every_slot(self):
        plan = fp.build(_inputs((10, 10), 60.0), 24)
        data = json.loads(json.dumps(fp.to_dict(plan, LONDON)))
        self.assertTrue(data["available"])
        self.assertEqual(len(data["slots"]), len(plan.slots))
        self.assertEqual(data["slots"][0]["local"], "2026-09-16 10:10")
        self.assertTrue(data["slots"][0]["start"].endswith("Z"))
        self.assertEqual(set(data["slots"][0]), {
            "start", "end", "local", "action", "socStartPct", "socEndPct", "pvKwh",
            "houseKwh", "importKwh", "exportKwh", "batteryKwh", "eventExportKwh"})
        self.assertEqual(data["sentences"], fp.sentences(plan, LONDON))
        self.assertEqual(data["summary"]["lowestAtLocal"], "2am tomorrow")
        self.assertEqual(data["reservePct"], 15.0)
        self.assertEqual([r["action"] for r in data["runs"]][:2], ["self", "sell"])
        self.assertTrue(all(r["reason"] for r in data["runs"]))

    def test_no_plan_is_still_a_whole_answer(self):
        data = json.loads(json.dumps(fp.to_dict(fp.build(None), LONDON)))
        self.assertFalse(data["available"])
        self.assertIsNone(data["summary"])
        self.assertEqual(data["slots"], [])
        self.assertTrue(data["sentences"][0].startswith("There is no plan"))

    def test_the_summary_finds_full_and_lowest(self):
        plan = fp.build(_inputs((21, 0), 40.0, pv_kwh=2.0), 12)
        head = fp.summary(plan)
        self.assertIsNotNone(head["full_at"])               # the dull-day fill
        self.assertFalse(head["full_now"])
        self.assertEqual(head["lowest_pct"], min(s.soc_end_pct for s in plan.slots))
        self.assertEqual(head["lowest_at"].astimezone(LONDON).hour, 2)
        self.assertIsNone(fp.summary(fp.build(None)))

    def test_the_low_point_is_where_the_level_turns_not_where_the_plan_ends(self):
        """A plan redone five minutes later ends five minutes later. Its smallest
        figure used to be that moving end, so three device states changed with
        every plan and the "lowest" named was not a low."""
        d = datetime(*DAY, tzinfo=LONDON).date()
        later = FS._pv(d, 20.0, days=5)
        said = set()
        for minute in (30, 35, 40, 45):
            plan = fp.build(_inputs((0, minute), 30.0), 24, later_pv=later)
            head = fp.summary(plan)
            self.assertTrue(head["falling_at_end"])
            self.assertEqual(head["lowest_at"].astimezone(LONDON).strftime("%H:%M"), "02:00")
            said.add(fp.lowest_words(head, LONDON, plan.made_at))
            self.assertIn("at about 2am.", fp.headline(plan, LONDON))
        self.assertEqual(said, {"2am"})

    def test_a_plan_that_ends_below_its_low_point_says_both(self):
        """The night's low is where the battery turns at 2am. A day later the plan
        ends lower than that and still falling. The low named stays the 2am one,
        the words say the end is lower, and the data carries the smallest figure."""
        d = datetime(*DAY, tzinfo=LONDON).date()
        plan = fp.build(_inputs((1, 30), 45.0), 24, later_pv=FS._pv(d, 20.0, days=5))
        head = fp.summary(plan)
        end = plan.slots[-1].soc_end_pct
        self.assertEqual(head["lowest_at"].astimezone(LONDON).strftime("%H:%M"), "02:00")
        self.assertGreater(head["lowest_pct"], end + 1.0)
        self.assertTrue(head["falling_at_end"])
        self.assertEqual(head["min_pct"], end)
        self.assertEqual(fp.to_dict(plan, LONDON)["summary"]["minPct"], end)
        text = " ".join(fp.sentences(plan, LONDON))
        self.assertIn(f"It is lower still when the plan ends, at {fp._pct(end)}, and falling.",
                      text)
        self.assertIn(f"Lower still, {fp._pct(end)} and falling, when the plan ends.",
                      fp.headline(plan, LONDON))

    def test_a_plan_that_rises_from_now_and_ends_lower_says_the_end(self):
        """Made during the 2am charge and cut off the next evening: the battery is
        lowest now only because it is about to be charged. "Lowest now" would be
        true and no use, and "lower still" after it reads as a contradiction."""
        d = datetime(*DAY, tzinfo=LONDON).date()
        none = FS._pv(d, 0.0, days=5)
        plan = fp.build(_inputs((2, 10), 60.0, pv=none), 20, later_pv=none)
        head = fp.summary(plan)
        self.assertTrue(head["lowest_is_now"])
        self.assertTrue(fp._ends_lower(head), "the fixture must end below where it starts")
        end = fp._pct(head["end_pct"])
        line = fp.headline(plan, LONDON)
        self.assertIn(f"Still falling when the plan ends, at {end}.", line)
        self.assertNotIn("Lowest now", line)
        self.assertNotIn("Lower still", line)
        text = " ".join(fp.sentences(plan, LONDON))
        self.assertIn(f"It is at 60% now and ends this plan lower, at {end} and still falling",
                      text)
        self.assertNotIn("It is lowest now", text)

    def test_lower_still_is_said_only_when_the_figures_differ_as_written(self):
        head = {"lowest_at": datetime(2026, 9, 17, 2, 0, tzinfo=LONDON),
                "falling_at_end": True, "lowest_pct": 28.4, "end_pct": 27.6}
        self.assertFalse(fp._ends_lower(head))               # both are written "28%"
        self.assertTrue(fp._ends_lower(dict(head, end_pct=27.4)))
        self.assertFalse(fp._ends_lower(dict(head, end_pct=27.4, falling_at_end=False)))
        self.assertFalse(fp._ends_lower(dict(head, end_pct=27.4, lowest_at=None)))

    def test_a_battery_that_only_falls_has_no_low_point(self):
        plan = fp.build(_inputs((19, 30), 80.0), 3)
        head = fp.summary(plan)
        self.assertIsNone(head["lowest_at"])
        self.assertEqual(head["lowest_pct"], plan.slots[-1].soc_end_pct)
        self.assertEqual(fp.lowest_words(head, LONDON, plan.made_at), "after this plan ends")
        data = json.loads(json.dumps(fp.to_dict(plan, LONDON)))
        self.assertIsNone(data["summary"]["lowestAt"])
        self.assertEqual(data["summary"]["lowestAtLocal"], "after this plan ends")
        self.assertTrue(data["summary"]["fallingAtEnd"])


class _Device:
    def __init__(self, states):
        self.states = dict(states)
        self.writes = []

    def updateStatesOnServer(self, states):
        self.writes.append(states)
        for s in states:
            self.states[s["key"]] = s["value"]


PLAN_STATES = {"planSummary": "", "planBatteryFullAt": "", "planBatteryLowestAt": "",
               "planBatteryLowestPct": -1}


class TestThePluginPublishesIt(unittest.TestCase):

    def setUp(self):
        import threading
        self.p = plugin.Plugin.__new__(plugin.Plugin)
        self.p.data_dir = _tmpdirs.mkdtemp()
        self.p.logger = MagicMock()
        self.p.store = {}
        self.p._state_lock = threading.RLock()
        self.p.modbus = MagicMock()
        self.p.pluginPrefs = {"fluxEnabled": True, "fluxCommissioned": True}
        self.p.latest_forecast_data = {}
        self.dev = _Device(PLAN_STATES)
        self.p._find_device = lambda type_id: self.dev if type_id == "batteryManager" else None
        self.inputs = _inputs((10, 10), 60.0)
        self.p._forward_plan_inputs = lambda: self.inputs

    def _file(self):
        with open(os.path.join(self.p.data_dir, plugin.FORWARD_PLAN_FILE),
                  encoding="utf-8") as fh:
            return json.load(fh)

    def test_before_the_first_plan_the_answer_says_so(self):
        out = self.p.get_dashboard_plan()
        self.assertFalse(out["available"])
        self.assertIn("not been worked out yet", out["stopped"])
        json.dumps(out)

    def test_a_refresh_publishes_the_api_the_file_and_the_states(self):
        self.p.store["flux_owner_reason"] = "an Axle event is running"
        self.p._forward_plan_refresh()
        out = self.p.get_dashboard_plan()
        self.assertTrue(out["available"])
        self.assertEqual(out["standingAside"], "an Axle event is running")
        self.assertEqual(self._file(), json.loads(json.dumps(out)))
        self.assertEqual(self.dev.states["planBatteryLowestAt"], "2am tomorrow")
        self.assertEqual(self.dev.states["planBatteryLowestPct"], 22)
        self.assertEqual(self.dev.states["planBatteryFullAt"], "not in this plan")
        # Something else has the inverter, and the state a person reads says so.
        self.assertTrue(self.dev.states["planSummary"].startswith(
            "Standing aside for now: an Axle event is running. Then: Running the house"))
        self.assertIn("Right now the Flux controller is standing aside: an Axle event "
                      "is running. The plan is what it does once that ends.",
                      out["sentences"])
        self.assertLessEqual(len(self.dev.states["planSummary"]), 255)

    def test_it_never_commands_or_reads_the_inverter(self):
        self.p._forward_plan_refresh()
        self.assertEqual(self.p.modbus.mock_calls, [])

    def test_states_are_written_only_when_they_change(self):
        self.p._forward_plan_refresh()
        self.assertEqual(len(self.dev.writes), 1)
        self.p._forward_plan_refresh()
        self.assertEqual(len(self.dev.writes), 1)

    def test_a_state_this_device_does_not_have_yet_is_not_written(self):
        self.dev = _Device({"planSummary": ""})
        self.p._forward_plan_refresh()
        self.assertEqual([s["key"] for s in self.dev.writes[0]], ["planSummary"])

    def test_no_battery_manager_device_is_not_a_fault(self):
        self.p._find_device = lambda type_id: None
        self.p._forward_plan_refresh()
        self.assertTrue(self.p.get_dashboard_plan()["available"])

    def test_a_good_plan_is_kept_while_a_new_one_cannot_be_made(self):
        self.p._forward_plan_refresh()
        self.inputs = _inputs((10, 10), None)                # the reading went away
        self.p._forward_plan_refresh()
        out = self.p.get_dashboard_plan()
        self.assertTrue(out["available"])
        self.assertIn("state of charge is unknown", out["heldBecause"])
        self.assertEqual(self.dev.states["planBatteryLowestAt"], "2am tomorrow")

    def test_a_held_plan_says_so_in_the_file_as_well(self):
        self.p._forward_plan_refresh()
        self.inputs = _inputs((10, 10), None)
        self.p._forward_plan_refresh()
        self.assertIn("state of charge is unknown", self._file()["heldBecause"])
        self.assertTrue(self._file()["available"])

    def test_a_plan_is_not_held_once_the_tariff_is_not_flux(self):
        """Holding is for a missed reading or a late forecast. A tariff that has
        changed, or a strategy not commissioned, is not a passing fault."""
        for change in ({"tariff_verified": False}, {"commissioned": False},
                       {"enabled": False}):
            self.inputs = _inputs((10, 10), 60.0)
            self.p._forward_plan_refresh()
            self.assertTrue(self.p.get_dashboard_plan()["available"])
            self.inputs = _inputs((10, 10), 60.0, **change)
            self.p._forward_plan_refresh()
            out = self.p.get_dashboard_plan()
            self.assertFalse(out["available"], change)
            self.assertEqual(self.dev.states["planBatteryLowestPct"], -1)
            self.assertFalse(self._file()["available"])

    def test_switched_off_there_is_no_plan_at_once_and_no_planning_is_done(self):
        self.p._forward_plan_refresh()
        self.assertTrue(self.p.get_dashboard_plan()["available"])
        self.p.pluginPrefs["fluxEnabled"] = False
        self.p._forward_plan_inputs = MagicMock(side_effect=AssertionError("planned"))
        self.p._forward_plan_refresh()
        out = self.p.get_dashboard_plan()
        self.assertFalse(out["available"])
        self.assertEqual(out["stopped"], "the Flux strategy is switched off")
        self.assertEqual(self.dev.states["planSummary"],
                         "No plan: the Flux strategy is switched off.")
        self.assertEqual(self._file()["stopped"], "the Flux strategy is switched off")
        json.dumps(out)
        # Said once: a second look rewrites nothing.
        os.remove(os.path.join(self.p.data_dir, plugin.FORWARD_PLAN_FILE))
        writes = len(self.dev.writes)
        self.p._forward_plan_refresh()
        self.assertFalse(os.path.exists(os.path.join(self.p.data_dir,
                                                     plugin.FORWARD_PLAN_FILE)))
        self.assertEqual(len(self.dev.writes), writes)

    def test_wanted_but_not_commissioned_says_so(self):
        self.p.pluginPrefs["fluxCommissioned"] = False
        self.p._forward_plan_refresh()
        self.assertEqual(self.p.get_dashboard_plan()["stopped"],
                         "the Flux strategy has not been commissioned")

    def test_inputs_that_cannot_be_built_are_a_passing_fault(self):
        self.p._forward_plan_refresh()
        self.p._forward_plan_inputs = MagicMock(side_effect=RuntimeError("boom"))
        self.p._forward_plan_refresh()                       # must not raise
        out = self.p.get_dashboard_plan()
        self.assertTrue(out["available"])
        self.assertEqual(out["heldBecause"], "the planner's inputs could not be put together")
        self.p._forward_plan_at -= plugin.FORWARD_PLAN_KEEP_S + 60
        self.p._forward_plan_refresh()
        self.assertFalse(self.p.get_dashboard_plan()["available"])

    def test_no_plan_is_not_dressed_as_a_plan_to_come(self):
        """With no plan to hold, "Standing aside for now ... Then:" has nothing
        to introduce. The owner is still given in standingAside."""
        self.p.store["flux_owner_reason"] = "a Happy Hour free import"
        self.inputs = _inputs((10, 10), None)
        self.p._forward_plan_refresh()
        out = self.p.get_dashboard_plan()
        self.assertFalse(out["available"])
        self.assertTrue(out["headline"].startswith("No plan"), out["headline"])
        self.assertEqual(out["standingAside"], "a Happy Hour free import")
        self.assertFalse(any("standing aside" in line for line in out["sentences"]))

    def test_an_inputs_fault_is_said_once_until_it_clears(self):
        def warned():
            return [c.args[0] for c in self.p.logger.warning.call_args_list
                    if "could not be worked out" in c.args[0]]
        good = self.p._forward_plan_inputs
        self.p._forward_plan_inputs = MagicMock(side_effect=RuntimeError("boom"))
        self.p._forward_plan_refresh()
        self.p._forward_plan_refresh()
        self.assertEqual(len(warned()), 1)
        self.assertIn("boom", warned()[0])
        self.assertTrue(warned()[0].isascii())
        self.p._forward_plan_inputs = good                   # it clears
        self.p._forward_plan_refresh()
        self.p._forward_plan_inputs = MagicMock(side_effect=RuntimeError("again"))
        self.p._forward_plan_refresh()
        self.assertEqual(len(warned()), 2)

    def test_a_held_plan_carries_who_has_the_inverter_now(self):
        self.p.store["flux_owner_reason"] = ""
        self.p._forward_plan_refresh()
        self.p.store["flux_owner_reason"] = "a Happy Hour free import"
        fresh = self.p.get_dashboard_plan()
        self.inputs = _inputs((10, 10), None)
        self.p._forward_plan_refresh()
        held = self.p.get_dashboard_plan()
        self.assertTrue(held["heldBecause"])
        self.assertEqual(held["standingAside"], "a Happy Hour free import")
        # ... and in its own words, so it cannot disagree with itself.
        self.assertEqual(held["headline"],
                         f"Standing aside for now: a Happy Hour free import. "
                         f"Then: {fresh['headline']}")
        self.assertEqual(len(held["sentences"]), len(fresh["sentences"]) + 1)
        self.assertIn("standing aside: a Happy Hour free import", held["sentences"][1])
        # ... and in the device state, which is where a control page reads it.
        self.assertTrue(self.dev.states["planSummary"].startswith(
            "Standing aside for now: a Happy Hour free import. Then: "))
        # The owner goes: the held plan's words go back to the plan's own.
        self.p.store["flux_owner_reason"] = ""
        self.p._forward_plan_refresh()
        again = self.p.get_dashboard_plan()
        self.assertTrue(again["heldBecause"])
        self.assertEqual(again["headline"], fresh["headline"])
        self.assertEqual(again["sentences"], fresh["sentences"])

    def test_a_summary_too_long_for_a_state_is_cut_at_a_word(self):
        short = "Running the house on its own until 4pm."
        self.assertEqual(self.p._plan_summary_text(short), short)
        long = " ".join(["standing"] * 60)
        cut = self.p._plan_summary_text(long)
        self.assertLessEqual(len(cut), 255)
        self.assertTrue(cut.endswith("standing..."))
        self.assertEqual(self.p._plan_summary_text(None), "")

    def test_a_missing_module_gives_its_own_reason(self):
        for name, words in (("_forward_plan", "the plan module could not be loaded"),
                            ("FLUX_AVAILABLE", "the Flux planner could not be loaded")):
            with patch.object(plugin, name, None if name.startswith("_") else False):
                self.p._forward_plan_refresh()
                self.assertEqual(self.p.get_dashboard_plan()["stopped"], words)
        with patch.object(plugin, "_london_tz", return_value=None):
            self.p._forward_plan_refresh()
            self.assertEqual(self.p.get_dashboard_plan()["stopped"],
                             "the time zone could not be worked out")

    def test_the_plan_is_built_with_the_days_after_tomorrow(self):
        later = object()
        self.p._flux_pv_forecast = MagicMock(return_value=later)
        with patch.object(plugin._forward_plan, "build",
                          wraps=plugin._forward_plan.build) as build:
            self.p._forward_plan_refresh()
        self.p._flux_pv_forecast.assert_called_once_with(include_ahead=True)
        self.assertIs(build.call_args.kwargs["later_pv"], later)

    def test_no_forecast_beyond_tomorrow_is_not_a_fault(self):
        self.p._flux_pv_forecast = MagicMock(side_effect=RuntimeError("no forecast"))
        self.p._forward_plan_refresh()
        self.assertTrue(self.p.get_dashboard_plan()["available"])

    def test_one_publisher_at_a_time(self):
        self.assertFalse(plugin._FORWARD_PLAN_PUBLISH_LOCK.locked())
        seen = []
        self.p._publish_plan_states = lambda payload: seen.append(
            plugin._FORWARD_PLAN_PUBLISH_LOCK.locked())
        self.p._forward_plan_refresh()
        self.assertEqual(seen, [True])
        self.assertFalse(plugin._FORWARD_PLAN_PUBLISH_LOCK.locked())

    def test_a_plan_twenty_minutes_old_is_still_kept(self):
        self.p._forward_plan_refresh()
        self.p._forward_plan_at -= 20 * 60
        self.inputs = _inputs((10, 10), None)
        self.p._forward_plan_refresh()
        self.assertTrue(self.p.get_dashboard_plan()["available"])
        self.assertEqual(plugin.FORWARD_PLAN_KEEP_S, 1800)

    def test_but_not_for_ever(self):
        self.p._forward_plan_refresh()
        self.p._forward_plan_at -= plugin.FORWARD_PLAN_KEEP_S + 1
        self.inputs = _inputs((10, 10), None)
        self.p._forward_plan_refresh()
        out = self.p.get_dashboard_plan()
        self.assertFalse(out["available"])
        self.assertEqual(self.dev.states["planBatteryLowestAt"], "")
        self.assertEqual(self.dev.states["planBatteryFullAt"], "")
        self.assertEqual(self.dev.states["planBatteryLowestPct"], -1)
        self.assertTrue(self.dev.states["planSummary"].startswith("No plan: "))
        self.assertFalse(self._file()["available"])

    def test_no_reading_yet_is_no_plan_with_the_reason(self):
        del self.p._forward_plan_inputs                      # the real one
        self.p.latest_inverter_data = {}
        self.p._forward_plan_refresh()
        self.assertIn("has not been read yet", self.p.get_dashboard_plan()["stopped"])

    def test_the_inputs_come_from_the_reading_the_poll_already_holds(self):
        del self.p._forward_plan_inputs
        self.p.latest_inverter_data = {"_read_at": 1234.0, "batterySoc": 55, "pvPowerWatts": 10,
                                       "homePowerWatts": 400, "gridPowerWatts": 390}
        self.p._flux_inputs = MagicMock(return_value="inputs")
        self.assertEqual(self.p._forward_plan_inputs(), "inputs")
        observed, read_at = self.p._flux_inputs.call_args.args
        self.assertEqual(read_at, 1234.0)
        self.assertEqual(observed["batterySoc"], 55.0)
        for broken in ({}, {"_read_at": 1.0}, {"_read_at": 1.0, "batterySoc": None,
                                               "pvPowerWatts": 1, "homePowerWatts": 1,
                                               "gridPowerWatts": 1}):
            self.p.latest_inverter_data = broken
            self.assertIsNone(self.p._forward_plan_inputs())
        self.assertEqual(self.p.modbus.mock_calls, [])

    def test_the_menu_item_logs_the_plan_in_sentences(self):
        self.p.store["flux_owner_reason"] = "an Axle event is running"
        with patch.object(plugin, "log") as log:
            self.assertTrue(self.p.menuShowPlan())
        said = [c.args[0] for c in log.call_args_list]
        self.assertTrue(all(line.startswith("[Plan] ") for line in said))
        self.assertIn("[Plan] This plan leaves out three things.", said)
        self.assertIn("standing aside: an Axle event is running.", said[1])
        self.assertTrue(all(line.isascii() for line in said))

    def test_the_solar_table_menu_item(self):
        self.p.forecast = MagicMock()
        self.p.forecast.get_shape_summary.return_value = ({9: 0.5, 12: 1.4}, 23)
        with patch.object(plugin, "log") as log:
            self.assertTrue(self.p.menuShowSolarShape())
        said = [c.args[0] for c in log.call_args_list]
        self.assertTrue(all(line.startswith("[Solar] ") and line.isascii() for line in said))
        self.assertTrue(any("not applied" in line for line in said))
        self.p.forecast = None
        with patch.object(plugin, "log") as log:
            self.assertTrue(self.p.menuShowSolarShape())
        self.assertEqual(log.call_args.kwargs.get("level"), "WARNING")

    def test_the_dashboard_serves_it_at_api_plan(self):
        self.p._forward_plan_refresh()
        h = object.__new__(web_dashboard._DashboardHandler)
        h.client_address = ("127.0.0.1", 51000)
        h.path = "/api/plan"
        h.headers = WD._Headers({})
        h._auth_token = ""
        h._plugin_ref = self.p
        h.sent = []
        h._send = lambda code, ctype, body, extra=None: h.sent.append((code, ctype, body))
        h.do_GET()
        code, ctype, body = h.sent[0]
        self.assertEqual((code, ctype), (200, "application/json"))
        self.assertEqual(json.loads(body)["summary"]["lowestAtLocal"], "2am tomorrow")

    def test_the_tick_has_a_stage_for_it(self):
        import _plugin_source
        src = _plugin_source.plugin_source()
        self.assertIn('with stage("plan ahead", now, "last_forward_plan", self._forward_plan_wait):', src)
        self.assertEqual(plugin.FORWARD_PLAN_INTERVAL, 300)


if __name__ == "__main__":
    unittest.main()
