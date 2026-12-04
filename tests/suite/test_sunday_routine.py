#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_sunday_routine.py
# Description: The household's Sunday routine (SigenEnergyManager 5.150.0): the
#              settings parser, the profile floor it puts under the learned curve,
#              the 2am charge that allows for it, the free-hour booking that prefers
#              the hours it falls in, and the plugin's settings and validation.
# Author:      CliveS & Claude Opus 5.5
# Date:        29-11-2026
# Version:     1.0
#
# CliveS, 29-Nov-2026: "washing and tumble drier is usually done in the morning and
# the roast dinner between 13:30/14:00 to 15:30/16:00". That morning the 2am charge
# stopped at 84% for a 12-1pm free hour; a wash before midday would have left the
# battery short of full when the hour ended, because one hour at the 10 kW charge
# limit cannot replace a morning's use and the wash together.

import unittest
from datetime import date, datetime, timezone
from unittest import mock
from zoneinfo import ZoneInfo

import flux_strategy as fs
import happy_hour_booking as hb
import test_flux_strategy as tf
import test_happy_hour_booking as tb
import test_happy_hour_plugin as tp   # installs the indigo stub, then imports plugin

plugin = tp.plugin
LONDON = ZoneInfo("Europe/London")
DAY    = (2026, 11, 29)                       # a Sunday
SUNDAY = date(*DAY)
THURSDAY = datetime(2026, 11, 26, 14, 0, tzinfo=LONDON).astimezone(timezone.utc)


def _routine():
    return (fs.routine_from_settings(6, "09:00-12:00", "3.5", "the washing and drying"),
            fs.routine_from_settings(6, "13:30-16:00", "2.0", "the roast"))


def _house(routine=(), daily_kwh=25.0, day_slots=None):
    return fs.HalfHourProfile([daily_kwh / 48.0] * 48, LONDON,
                              day_slots=day_slots, routine=routine)


def _at(h, m=0, day=SUNDAY):
    return fs._wall(LONDON, day, fs.time(h, m))


class TestTheSettings(unittest.TestCase):

    def test_the_usual_forms_are_read(self):
        a = fs.routine_from_settings(6, "09:00-12:00", "3.5")
        self.assertEqual((a.start, a.end, a.kwh, a.hours), (fs.time(9), fs.time(12), 3.5, 3.0))
        b = fs.routine_from_settings(6, " 13:30 to 16:00 ", 2)
        self.assertEqual((b.start, b.end, b.hours), (fs.time(13, 30), fs.time(16), 2.5))
        self.assertEqual(fs.routine_from_settings(6, "9.00-12.30", "1").end, fs.time(12, 30))

    def test_blank_or_nothing_switches_it_off(self):
        for span, kwh in (("", "3.5"), (None, "3.5"), ("09:00-12:00", ""),
                          ("09:00-12:00", "0"), ("   ", "2")):
            self.assertIsNone(fs.routine_from_settings(6, span, kwh), (span, kwh))

    def test_a_setting_that_cannot_be_used_says_why(self):
        bad = (("09:15-12:00", "3", "half hour"), ("12:00-09:00", "3", "end after"),
               ("12:00-12:00", "3", "end after"), ("morning", "3", "should look like"),
               ("25:00-26:00", "3", "within the day"),
               ("09:00-12:00", "lots", "not a number"), ("09:00-12:00", "50", "between 0 and 30"),
               ("09:00-12:00", "-1", "between 0 and 30"), ("09:00-12:00", "nan", "between 0 and 30"))
        for span, kwh, words in bad:
            with self.assertRaises(ValueError, msg=(span, kwh)) as ctx:
                fs.routine_from_settings(6, span, kwh)
            self.assertIn(words, str(ctx.exception), (span, kwh))


class TestTheProfileFloor(unittest.TestCase):

    def test_inside_the_span_the_rate_is_the_curve_plus_the_habit(self):
        plain, busy = _house(), _house(_routine())
        base = plain.kwh_between(_at(9), _at(12))
        self.assertAlmostEqual(busy.kwh_between(_at(9), _at(12)), base + 3.5, places=9)
        self.assertAlmostEqual(busy.kwh_between(_at(13, 30), _at(16)),
                               plain.kwh_between(_at(13, 30), _at(16)) + 2.0, places=9)

    def test_outside_the_span_and_on_other_days_nothing_changes(self):
        plain, busy = _house(), _house(_routine())
        for a, b in ((_at(0), _at(9)), (_at(12), _at(13, 30)), (_at(16), _at(23, 30))):
            self.assertAlmostEqual(busy.kwh_between(a, b), plain.kwh_between(a, b), places=9)
        saturday = date(2026, 11, 28)
        self.assertAlmostEqual(busy.kwh_between(_at(9, day=saturday), _at(12, day=saturday)),
                               plain.kwh_between(_at(9, day=saturday), _at(12, day=saturday)),
                               places=9)

    def test_a_whole_sunday_carries_the_two_habits_once(self):
        plain, busy = _house(), _house(_routine())
        whole = (_at(0), fs._wall(LONDON, date(2026, 11, 30), fs.time(0)))
        self.assertAlmostEqual(busy.kwh_between(*whole), plain.kwh_between(*whole) + 5.5,
                               places=9)

    def test_a_learned_curve_that_already_carries_the_roast_is_not_counted_twice(self):
        """A floor, not an addition: where the Sunday curve is already above the
        floor (the roast mostly is), it stands as it was."""
        sunday = [25.0 / 48.0] * 48
        for i in range(27, 32):                   # 13:30-16:00 learned at 3 kWh extra
            sunday[i] += 3.0 / 5.0
        learned = _house(day_slots={6: sunday})
        both    = _house(_routine(), day_slots={6: sunday})
        self.assertAlmostEqual(both.kwh_between(_at(13, 30), _at(16)),
                               learned.kwh_between(_at(13, 30), _at(16)), places=9)
        # ...while the thin morning still gets its floor.
        self.assertGreater(both.kwh_between(_at(9), _at(12)),
                           learned.kwh_between(_at(9), _at(12)) + 3.4)

    def test_an_unusable_entry_is_dropped_not_fatal(self):
        odd = fs.RoutineLoad(weekday=6, start=fs.time(9, 15), end=fs.time(12), kwh=3.0)
        neg = fs.RoutineLoad(weekday=9, start=fs.time(9), end=fs.time(12), kwh=3.0)
        prof = _house((odd, neg, "not a habit"))
        self.assertEqual(prof.routine, ())
        self.assertAlmostEqual(prof.kwh_between(_at(9), _at(12)),
                               _house().kwh_between(_at(9), _at(12)), places=9)

    def test_it_follows_the_wall_clock_across_the_summer_change(self):
        """29 Mar 2026 is the spring-forward Sunday: the laundry span is still
        9am to midday local, three real hours."""
        spring = date(2026, 3, 29)
        plain, busy = _house(), _house(_routine())
        self.assertAlmostEqual(
            busy.kwh_between(_at(9, day=spring), _at(12, day=spring))
            - plain.kwh_between(_at(9, day=spring), _at(12, day=spring)), 3.5, places=9)


class TestTheWalkCountsTheFreeHouseLoad(unittest.TestCase):

    def test_the_house_load_in_a_free_hour_is_reported(self):
        sim = fs.SimInputs(site=tf._site(), house=_house(_routine()),
                           pv=tf._pv(SUNDAY, 0.0), commitments=(tf._free(DAY, 14, 15),))
        r = fs.walk(sim.site, fs.build_steps(sim, _at(14), _at(15)), 10.0)
        self.assertAlmostEqual(r.free_house_kwh, 25.0 / 24.0 + 2.0 / 2.5, places=6)

    def test_no_free_window_means_no_free_house_load(self):
        sim = fs.SimInputs(site=tf._site(), house=_house(), pv=tf._pv(SUNDAY, 0.0))
        r = fs.walk(sim.site, fs.build_steps(sim, _at(14), _at(15)), 10.0)
        self.assertEqual(r.free_house_kwh, 0.0)


class TestTheOvernightCharge(unittest.TestCase):
    """29-Nov-2026 in miniature: 2am, battery at 18.7%, about 2 kWh of sun, a
    12-1pm free hour booked, and a wash done in the morning."""

    def _plan(self, routine):
        i = tf._inputs((2, 0), soc_pct=18.7, day=DAY, house=_house(routine),
                       pv=tf._pv(SUNDAY, 2.0), commitments=(tf._free(DAY, 12, 13),),
                       bands=tf._bands(SUNDAY, _at(2)))
        return i, fs.plan(i)

    def _at_one_pm(self, inputs, decision):
        sim = fs.SimInputs(site=inputs.site, house=_house(_routine()), pv=inputs.pv,
                           commitments=inputs.commitments)
        start = decision.charge_cutoff_pct / 100.0 * inputs.site.capacity_kwh
        end = fs.walk(inputs.site, fs.build_steps(sim, _at(5), _at(13)), start).end_kwh
        return end / inputs.site.capacity_kwh * 100.0

    def test_the_charge_buys_for_the_wash_and_the_roast(self):
        _i, plain = self._plan(())
        _i, busy  = self._plan(_routine())
        self.assertEqual((plain.mode, busy.mode), (fs.MODE_CHARGE, fs.MODE_CHARGE))
        self.assertGreater(busy.planned_kwh, plain.planned_kwh + 2.5)
        self.assertIn("free Happy Hour electricity", busy.reason)

    def test_the_free_hour_still_ends_with_a_full_battery_after_a_morning_wash(self):
        i, plain = self._plan(())
        j, busy  = self._plan(_routine())
        self.assertLess(self._at_one_pm(i, plain), 92.0)      # the fault: short of full
        self.assertGreaterEqual(self._at_one_pm(j, busy), 97.0)

    def test_an_ordinary_weekday_is_planned_exactly_as_before(self):
        wed = (2026, 11, 25)
        d = date(*wed)
        kw = dict(soc_pct=18.7, day=wed, pv=tf._pv(d, 2.0), bands=tf._bands(d, fs._wall(LONDON, d, fs.time(2))))
        plain = fs.plan(tf._inputs((2, 0), house=_house(()), **kw))
        busy  = fs.plan(tf._inputs((2, 0), house=_house(_routine()), **kw))
        self.assertEqual(plain.control_key(), busy.control_key())
        self.assertAlmostEqual(plain.planned_kwh, busy.planned_kwh, places=6)


class TestTheBookingPrefersTheBusyHours(unittest.TestCase):

    def _plan(self, routine, tokens=7, pv_kwh=2.0):
        return hb.plan_day(day=SUNDAY, slots=tb._slots(SUNDAY), tokens=tokens,
                           tokens_per_hour=2, now=THURSDAY, tz=LONDON, site=tb._site(),
                           house=_house(routine), pv=tb._pv(pv_kwh, day=SUNDAY, days=(SUNDAY,)),
                           per_hour_kwh=10.0, scheme_end=date(2027, 2, 14))

    def test_without_a_routine_ties_still_go_to_the_later_hours(self):
        self.assertEqual(tb._local_hours(self._plan(()).book), [13, 14])
        self.assertEqual(tb._local_hours(self._plan((), tokens=2).book), [14])

    def test_with_the_routine_the_hours_over_the_wash_and_the_roast_are_chosen(self):
        p = self._plan(_routine())
        self.assertEqual(p.outcome, hb.BOOK)
        self.assertEqual(tb._local_hours(p.book), [11, 14])
        self.assertEqual(tb._local_hours(self._plan(_routine(), tokens=2).book), [11])

    def test_the_reported_value_is_still_the_battery_figure(self):
        """The message says what the battery banks; the kitchen's share is not
        added to it, so the booked note does not overstate the hour."""
        p = self._plan(_routine())
        self.assertAlmostEqual(p.useful_kwh, 20.0, places=1)

    def test_house_load_alone_never_turns_a_hold_into_a_booking(self):
        """Whether to spend tokens is the battery's figure: a busy kitchen on a
        day the battery cannot use the hour keeps the tokens for a duller Sunday."""
        with mock.patch.object(hb, "free_energy_kwh",
                               side_effect=lambda *a, **k: (1.0 if a[3] else 0.0, 9.0)):
            p = self._plan(_routine())
        self.assertEqual(p.outcome, hb.HOLD_BRIGHT)
        self.assertEqual(p.book, ())

    def test_useful_free_kwh_is_unchanged_for_its_callers(self):
        args = (tb._site(), _house(_routine()), tb._pv(2.0, day=SUNDAY, days=(SUNDAY,)),
                tb._slots(SUNDAY, hours=(14,)), SUNDAY, LONDON, 10.0)
        self.assertEqual(hb.useful_free_kwh(*args), hb.free_energy_kwh(*args)[0])
        self.assertGreater(hb.free_energy_kwh(*args)[1], 1.5)


class TestThePluginSettings(unittest.TestCase):

    def test_never_saved_settings_give_this_house_s_routine(self):
        p = tp._mk()
        for key in ("sundayLaundryHours", "sundayRoastHours"):
            p.pluginPrefs.pop(key, None)
        got = p._weekly_routine()
        self.assertEqual([(r.start, r.end, r.kwh, r.weekday) for r in got],
                         [(fs.time(9), fs.time(12), 3.5, 6), (fs.time(13, 30), fs.time(16), 2.0, 6)])

    def test_the_defaults_match_the_dialog(self):
        import xml.etree.ElementTree as ET
        import os
        tree = ET.parse(os.path.join(os.path.dirname(os.path.abspath(plugin.__file__)),
                                     "PluginConfig.xml"))
        fields = {f.get("id"): f.get("defaultValue") for f in tree.iter("Field")}
        for _n, hours_key, kwh_key, d_hours, d_kwh in plugin.WEEKLY_ROUTINE_PREFS:
            self.assertEqual(fields.get(hours_key), d_hours)
            self.assertEqual(fields.get(kwh_key), d_kwh)

    def test_cleared_hours_switch_a_habit_off(self):
        p = tp._mk(prefs={"sundayLaundryHours": "", "sundayRoastHours": "14:00-15:30",
                          "sundayRoastKwh": "1.5"})
        got = p._weekly_routine()
        self.assertEqual([(r.start, r.end, r.kwh) for r in got],
                         [(fs.time(14), fs.time(15, 30), 1.5)])

    def test_an_empty_house_has_no_routine(self):
        p = tp._mk(prefs={"sundayLaundryHours": "09:00-12:00", "sundayLaundryKwh": "3.5"})
        p.store["away_active"] = True
        self.assertEqual(p._weekly_routine(), ())

    def test_a_bad_setting_is_left_out_and_warned_about_once(self):
        p = tp._mk(prefs={"sundayLaundryHours": "morning", "sundayLaundryKwh": "3.5",
                          "sundayRoastHours": "13:30-16:00", "sundayRoastKwh": "2"})
        with mock.patch.object(plugin, "log") as logged:
            first  = p._weekly_routine()
            second = p._weekly_routine()
        self.assertEqual(len(first), 1)
        self.assertEqual(first, second)
        warnings = [c for c in logged.call_args_list if c.kwargs.get("level") == "WARNING"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("washing and drying", warnings[0].args[0])

    def test_the_dialog_refuses_a_setting_it_cannot_use(self):
        p = tp._mk()
        ok = p.validatePrefsConfigUi({"sundayLaundryHours": "09:00-12:00", "sundayLaundryKwh": "3.5",
                                      "sundayRoastHours": "", "sundayRoastKwh": ""})
        self.assertTrue(ok[0])
        bad = p.validatePrefsConfigUi({"sundayLaundryHours": "9:15-12:00", "sundayLaundryKwh": "3.5",
                                       "sundayRoastHours": "13:30-16:00", "sundayRoastKwh": "lots"})
        self.assertFalse(bad[0])
        self.assertIn("half hour", bad[2]["sundayLaundryHours"])
        self.assertIn("not a number", bad[2]["sundayRoastKwh"])
        self.assertTrue(bad[2]["sundayLaundryHours"][0].isupper())

    def test_the_planner_and_the_booking_both_receive_the_routine(self):
        """Both HalfHourProfile call sites pass routine=, so the 2am charge and the
        booking plan against the same Sunday."""
        import _plugin_source
        src = _plugin_source.plugin_class_source()
        self.assertEqual(src.count("routine=self._weekly_routine()"), 2)
        self.assertEqual(src.count("_flux_strategy.HalfHourProfile("), 2)


if __name__ == "__main__":
    unittest.main()
