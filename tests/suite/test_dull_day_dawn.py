#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_dull_day_dawn.py
# Description: A day too dull to have an hour of useful sun still has a morning.
#              On 24-12-2026 the forecast sat about the 500 Wh line, so each
#              refresh gave the day a dawn or took it away: the battery at dawn
#              read 28, 6, 27, 7, 28, 7 kWh between 8:32am and 12:32pm, and the
#              manager planned for the wrong day. Also what the Battery Manager
#              device shows as the battery at dawn: the plan ahead's figure.
#              The hourly figures are made up, in the shape of that day.
# Author:      CliveS & Claude Opus 5.6
# Date:        24-12-2026
# Version:     1.0

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_dashboard_figures as DF            # noqa: E402  (stubs indigo, imports plugin)
import plugin                                  # noqa: E402
import battery_manager as bm                   # noqa: E402

UTC    = timezone.utc
LONDON = ZoneInfo("Europe/London")

DULL   = {9: 180, 10: 310, 11: 380, 12: 370, 13: 330, 14: 160}
BRIGHT = {9: 300, 10: 900, 11: 1900, 12: 1900, 13: 1400, 14: 700}


def _hours(day, shape):
    return {f"{day} {hour:02d}:00:00": wh for hour, wh in shape.items()}


def _dawns(*days):
    """What the forecast module makes of those days: the first hour of 500 Wh or more."""
    out = {}
    for day, shape in days:
        for hour in sorted(shape):
            if shape[hour] >= 500:
                out[day] = datetime.fromisoformat(f"{day} {hour:02d}:00").replace(
                    tzinfo=LONDON).astimezone(UTC)
                break
    return out


def _snapshot(when, today, tomorrow, soc=82.0, **extra):
    """The house at a London time, with the two days' hourly forecasts."""
    now = datetime.fromisoformat(when).replace(tzinfo=LONDON)
    day, nxt = now.date().isoformat(), (now.date() + timedelta(days=1)).isoformat()
    fields = dict(
        now=now.astimezone(UTC), current_soc_pct=soc, capacity_kwh=35.0,
        health_cutoff_pct=1.0, reserve_floor_pct=15.0, efficiency=0.94,
        forecast_p50=_hours(day, today), dawn_times=_dawns((day, today), (nxt, tomorrow)),
        forecast_date=day, consumption_profile=[0.5] * 48,
        corrected_today_kwh=sum(today.values()) / 1000.0,
        corrected_tomorrow_kwh=sum(tomorrow.values()) / 1000.0)
    fields.update(extra)
    return bm.ManagerSnapshot(**fields)


def _balance(*args, **extra):
    return bm.BatteryManager()._calculate_24h_balance(_snapshot(*args, **extra))


def _clock(moment):
    return moment.astimezone(LONDON).strftime("%d %H:%M")


class TestADullDayKeepsItsMorning(unittest.TestCase):

    def test_a_forecast_about_the_line_no_longer_moves_the_answer_by_a_day(self):
        for when in ("2026-12-24 08:32", "2026-12-24 10:32", "2026-12-24 12:32",
                     "2026-12-24 13:30"):
            got = [_balance(when, shape, BRIGHT)
                   for shape in (DULL, {**DULL, 13: 505}, {**DULL, 11: 505})]
            levels = [b.battery_at_dawn_kwh for b in got]
            self.assertLess(max(levels) - min(levels), 3.0, (when, levels))
            self.assertEqual(len({b.refill_is_today for b in got}), 1, when)

    def test_the_morning_of_a_dull_day_ends_at_noon(self):
        self.assertEqual(_clock(_balance("2026-12-24 08:32", DULL, BRIGHT).dawn_dt), "24 12:00")
        # and an hour of sun that only comes after noon is no later a morning
        late = {**DULL, 13: 505}
        self.assertEqual(_clock(_balance("2026-12-24 08:32", late, BRIGHT).dawn_dt), "24 12:00")
        # at noon the next one is tomorrow's
        for when in ("2026-12-24 12:00", "2026-12-24 12:30", "2026-12-24 22:00"):
            self.assertEqual(_clock(_balance(when, DULL, BRIGHT).dawn_dt), "25 10:00", when)

    def test_the_night_before_a_dull_day_is_planned_for_that_day(self):
        # in the cheap hours of the dull day itself
        got = _balance("2026-12-24 02:30", DULL, BRIGHT, soc=30.0)
        self.assertIs(got.refill_is_today, True)
        self.assertEqual(got.solar_used_kwh, round(sum(DULL.values()) / 1000.0, 2))
        self.assertAlmostEqual(got.hours_to_dawn, 9.5)
        # and in the evening before it
        got = _balance("2026-12-23 22:00", BRIGHT, DULL, soc=30.0,
                       dawn_times=_dawns(("2026-12-23", BRIGHT), ("2026-12-25", BRIGHT)))
        self.assertEqual(_clock(got.dawn_dt), "24 12:00")
        self.assertIs(got.refill_is_today, False)
        self.assertEqual(got.solar_used_kwh, round(sum(DULL.values()) / 1000.0, 2))

    def test_the_battery_is_not_emptied_for_the_bright_day_after(self):
        # A very bright tomorrow makes room worth having, but today comes first.
        sunny = {hour: 10000 for hour in range(9, 16)}
        snap = _snapshot("2026-02-10 02:30", DULL, sunny, soc=95.0, export_enabled=True)
        self.assertIs(bm.BatteryManager().compute_flood_preview(snap)["would_fire"], False)

    def test_every_other_day_is_as_it_was(self):
        for when, dawn in (("2026-12-24 02:30", "24 10:00"), ("2026-12-24 09:59", "24 10:00"),
                           ("2026-12-24 10:00", "25 10:00"), ("2026-12-24 22:00", "25 10:00")):
            self.assertEqual(_clock(_balance(when, BRIGHT, BRIGHT).dawn_dt), dawn, when)

    def test_noon_is_noon_by_the_house_clock(self):
        got = _balance("2026-10-20 08:00", DULL, BRIGHT)
        self.assertEqual(got.dawn_dt.astimezone(UTC).strftime("%H:%M"), "11:00")   # BST

    def test_with_no_forecast_the_seven_oclock_stand_in_is_kept(self):
        for when, dawn in (("2026-12-24 03:00", "24 07:00"), ("2026-12-24 06:59", "24 07:00"),
                           ("2026-12-24 07:00", "25 07:00"), ("2026-12-24 07:30", "25 07:00"),
                           ("2026-12-24 08:32", "25 07:00")):
            got = _balance(when, {}, {}, dawn_times={}, forecast_valid=False)
            self.assertEqual(_clock(got.dawn_dt), dawn, when)

    def test_two_dull_days_running(self):
        # nothing over the line on any day held: the hourly figures still say
        # that today is known, and known to be dull
        self.assertEqual(_clock(_balance("2026-12-24 08:32", DULL, DULL).dawn_dt), "24 12:00")
        # and that evening tomorrow is known too, being in the same forecast
        self.assertEqual(_clock(_balance("2026-12-24 22:00", DULL, DULL).dawn_dt), "25 12:00")

    def test_after_midnight_with_yesterdays_forecast_still_in_hand(self):
        # "today" of the forecast is the 23rd, and the 24th is its dull tomorrow
        got = _balance("2026-12-24 00:10", {}, {}, soc=40.0,
                       forecast_p50=_hours("2026-12-23", BRIGHT), forecast_date="2026-12-23",
                       corrected_today_kwh=7.0, corrected_tomorrow_kwh=1.7,
                       dawn_times=_dawns(("2026-12-23", BRIGHT), ("2026-12-25", BRIGHT)))
        self.assertEqual(_clock(got.dawn_dt), "24 12:00")
        self.assertIs(got.refill_is_today, True)
        self.assertEqual(got.solar_used_kwh, 1.7)

    def test_a_dull_day_is_still_not_daytime_for_selling(self):
        self.assertIs(_balance("2026-12-24 11:30", DULL, BRIGHT).is_daytime, False)


class TestTheDeviceShowsThePlan(unittest.TestCase):

    def setUp(self):
        # the made-up plan and the pinned sunrise of the dashboards' own tests
        self.kit = DF.TestDawnOnTheStatusReply()
        self.kit.setUp()
        self.addCleanup(self.kit.doCleanups)

    def _states(self, flux=True, plan=None, decision=None, held=False):
        p = self.kit._plugin()
        if flux:
            p.pluginPrefs.update(fluxEnabled=True, fluxCommissioned=True)
        p.store.update(vpp_active=False, import_active=False, export_active=False,
                       import_scheduled_time=None)
        p._forward_plan_payload = plan
        if held:
            p.store["dawn_forecast_held"] = True
        dev = MagicMock()
        dev.states = {}
        p._find_device = lambda *_a, **_k: dev
        snap = MagicMock()
        snap.now = datetime.now(UTC)
        p._update_manager_device(decision or p.latest_decision, snap)
        sent = dev.updateStatesOnServer.call_args_list[0].args[0]
        got = {s["key"]: s["value"] for s in sent}
        return got["socAtDawn"], got["dawnViable"]

    def test_the_plans_figure_with_the_night_charge_in_it(self):
        self.assertEqual(self._states(plan=self.kit._plan()), ("36.0", "True"))

    def test_the_plans_verdict_when_it_runs_out(self):
        plan = self.kit._plan(level=40.0)          # it goes down to 10% on the way
        self.assertEqual(self._states(plan=plan), ("16.0", "False"))

    def test_the_same_figure_as_the_dashboards(self):
        p = self.kit._plugin()
        p.pluginPrefs.update(fluxEnabled=True, fluxCommissioned=True)
        p._forward_plan_payload = plan = self.kit._plan(level=71.0)
        shown = self.kit._decision(p)
        self.assertEqual(self._states(plan=plan)[0], str(shown["soc_at_dawn_kwh"]))

    def test_with_no_plan_to_go_by_it_is_blank_and_never_the_managers_sum(self):
        for plan in (None, self.kit._plan(minutes_old=20), self.kit._plan(heldBecause="no reading")):
            self.assertEqual(self._states(plan=plan), ("", ""))

    def test_a_decision_with_no_dawn_of_its_own_does_not_blank_the_plans(self):
        driven = bm.Decision(action=bm.ACTION_VPP_EXPORT, reason="VPP event active")
        self.assertEqual(self._states(plan=self.kit._plan(), decision=driven), ("36.0", "True"))

    def test_with_flux_off_the_managers_own_sum_stands(self):
        # the manager does the night itself then, and there is no plan ahead
        self.assertEqual(self._states(flux=False), ("0.3", "False"))
        driven = bm.Decision(action=bm.ACTION_VPP_EXPORT, reason="VPP event active")
        self.assertEqual(self._states(flux=False, decision=driven), ("", ""))

    def test_while_the_manager_is_held_it_is_blank(self):
        self.assertEqual(self._states(plan=self.kit._plan(), held=True), ("", ""))

    def test_a_fault_working_it_out_leaves_it_blank_and_the_rest_written(self):
        self.kit.sunrise.side_effect = RuntimeError("boom")
        self.assertEqual(self._states(plan=self.kit._plan()), ("", ""))


    def test_the_device_does_not_make_the_page_repeat_its_warning(self):
        p = self.kit._plugin()
        p.logger = MagicMock()
        p.pluginPrefs.update(fluxEnabled=True, fluxCommissioned=True)
        p._forward_plan_payload = None
        p._manager_dawn_follows = MagicMock(side_effect=RuntimeError("boom"))
        p._sale_before = MagicMock(return_value=False)      # whatever the time of day
        for _ in range(3):
            self.kit._decision(p)
            self.assertEqual(p._dawn_states(p.latest_decision), ("", ""))
        self.assertEqual(p.logger.warning.call_count, 1)


class TestTheDashboardsGoByTheSameMorning(unittest.TestCase):
    """_manager_dawn_follows judges which morning the manager's own sum runs to."""

    def _follows(self, when, sunrise, forecast):
        p = DF._status_plugin()
        return p._manager_dawn_follows(
            datetime.fromisoformat(sunrise).replace(tzinfo=LONDON).astimezone(UTC),
            datetime.fromisoformat(when).replace(tzinfo=LONDON).astimezone(UTC), forecast)

    def test_a_dull_day(self):
        forecast = {"_dawn_times": _dawns(("2026-12-24", DULL), ("2026-12-25", BRIGHT)),
                    "_hourly_p50_today": _hours("2026-12-24", DULL)}
        # 5am: the next sunrise is today's, and the manager's sum runs to noon today
        self.assertIs(self._follows("2026-12-24 05:00", "2026-12-24 08:27", forecast), True)
        # 9:30am: the next sunrise is tomorrow's, and the sum still runs to noon today
        self.assertIs(self._follows("2026-12-24 09:30", "2026-12-25 08:27", forecast), False)
        self.assertIs(self._follows("2026-12-24 12:30", "2026-12-25 08:27", forecast), True)


class TestTheWordsInTheLog(unittest.TestCase):

    def test_both_reports_call_it_sunrise(self):
        import _plugin_source
        src = _plugin_source.plugin_source()
        self.assertNotIn("SOC at dawn", src)
        self.assertEqual(src.count("_sunrise_words("), 3)           # the function and its two callers

    def test_what_they_say(self):
        self.assertEqual(plugin._sunrise_words("21.1", "True"),
                         "Battery about 21.1 kWh  |  Lasts until then: yes")
        self.assertEqual(plugin._sunrise_words("4.2", "False"),
                         "Battery about 4.2 kWh  |  Lasts until then: no")
        for blank in ("", None, "  "):
            self.assertEqual(plugin._sunrise_words(blank, ""), "Not worked out just now")


if __name__ == "__main__":
    unittest.main()
