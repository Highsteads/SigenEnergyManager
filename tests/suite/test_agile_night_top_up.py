#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_agile_night_top_up.py
# Description: On Agile a full battery is not charged for a minute every few minutes. A
#              dull day is short by more than the battery holds, so the plan always wanted
#              a charge to 98%, and began one each time the house had taken a tenth of a
#              per cent. Now it waits for room for 2 kWh (AGILE_TOP_UP_KWH).
# Author:      CliveS & Claude Opus 5.6
# Date:        24-12-2026
# Version:     1.0

import unittest

from test_agile_morning import DD, LONDON, _decide, _slots, _walk, bm

CHEAP_NIGHT = dict(at1=15.0, at2=15.0, at3=15.0, at4=15.0, at5=15.0)
THIRTY_SIX  = dict(weekday_kwh=36.0, monday_kwh=36.0)


def _charges(bought, step):
    """How many separate charges are in what _walk says was bought."""
    begun, last = 0, None
    for at, kwh, _ in bought:
        minute = int(at[:2]) * 60 + int(at[3:])
        if kwh * 60 / step > 5.0:                   # 11 kW is the charger, 1 kW the house
            begun += last is None or minute - last > step
            last   = minute
    return begun


class TestAFullBattery(unittest.TestCase):

    def _at(self, when, soc, **extra):
        slots = extra.pop("slots", None) or _slots(**CHEAP_NIGHT)
        return _decide(when, soc, slots=slots, **THIRTY_SIX, **extra)

    def test_a_tenth_of_a_per_cent_is_not_bought(self):
        for soc in (97.9, 97.0, 95.0):
            got = self._at("03:00", soc)
            self.assertEqual(got.action, bm.ACTION_SELF_CONSUMPTION, soc)
            self.assertIn(f"the battery is at {soc:.0f}%", got.reason)
            self.assertFalse(got.import_held)

    def test_room_for_two_units_is(self):
        """2 kWh of 35 is 5.7%, so from 92.2% down."""
        self.assertEqual(self._at("03:00", 92.4).action, bm.ACTION_SELF_CONSUMPTION)
        got = self._at("03:00", 92.2)
        self.assertEqual(got.action, bm.ACTION_START_IMPORT)
        self.assertEqual(got.target_soc_pct, bm.FULL_BATTERY_PCT)

    def test_a_queued_charge_goes_by_the_room_it_will_have(self):
        """97% at 9pm is 6 kWh down by 3am, when it is cheap."""
        slots = _slots("2026-12-21") + _slots("2026-12-22", at3=5.0, at4=5.0, at5=5.0, at6=5.0)
        got = _decide("21:00", 97.0, slots=slots, weekday_kwh=50.0, monday_kwh=50.0)
        self.assertEqual(got.action, bm.ACTION_SCHEDULE_IMPORT, got.reason)
        self.assertEqual(got.scheduled_time.astimezone(LONDON).hour, 3)

    def test_one_already_queued_is_not_dropped_for_a_hair(self):
        self.assertEqual(self._at("03:00", 94.0).action, bm.ACTION_SELF_CONSUMPTION)
        self.assertEqual(self._at("03:00", 94.0, import_pending=True).action,
                         bm.ACTION_START_IMPORT)
        self.assertEqual(self._at("03:00", 97.0, import_pending=True).action,
                         bm.ACTION_SELF_CONSUMPTION)

    def test_a_small_charge_below_full_is_made_as_before(self):
        """1.3 kWh at 45%: what is asked is whether the battery is full."""
        got = _decide("11:00", 45.0, slots=_slots(at11=20.0))
        self.assertEqual(got.action, bm.ACTION_START_IMPORT)
        self.assertLess(got.import_kwh, bm.AGILE_TOP_UP_KWH)

    def test_the_power_cut_reserve_is_never_kept_waiting(self):
        got = _decide("03:00", 97.0, today=DD.BRIGHT, slots=_slots(**CHEAP_NIGHT),
                      dawn_target_pct=99.0, weekday_kwh=8.0, monday_kwh=8.0,
                      corrected_today_kwh=40.0)
        self.assertEqual(got.import_purpose, "reserve", got.reason)
        self.assertEqual(got.action, bm.ACTION_START_IMPORT)

    def test_a_high_reserve_does_not_repeat_at_full(self):
        """95% by dawn cannot be had by a charge that stops at 98%."""
        for soc, action in ((97.9, bm.ACTION_SELF_CONSUMPTION), (94.9, bm.ACTION_START_IMPORT)):
            got = _decide("03:00", soc, today=DD.BRIGHT, slots=_slots(**CHEAP_NIGHT),
                          dawn_target_pct=95.0, corrected_today_kwh=40.0)
            self.assertEqual(got.action, action, (soc, got.reason))

    def test_a_dull_night_has_two_charges_not_twenty(self):
        _, bought = _walk("01:00", "06:00", 60.0, DD.DULL, _slots(**CHEAP_NIGHT), step=1,
                          **THIRTY_SIX)
        self.assertIn(_charges(bought, 1), (1, 2, 3))


if __name__ == "__main__":
    unittest.main()
