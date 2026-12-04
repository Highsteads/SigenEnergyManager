#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_flux_restart_bar.py
# Description: The peak sale, once stopped for being too small, starts again only at
#              a higher bar (MIN_RESTART_KWH), so it does not flip sell / stop every few
#              minutes as the spare hovers around MIN_TRADE_KWH.
# Author:      CliveS & Claude Opus 5.5
# Date:        04-12-2026
# Version:     1.0
#
# Live case, 04-12-2026: a dull evening, no session after 6pm. The spare read 0.5 kWh
# at 18:03 (stop), 0.8 at 18:04 (sell), 0.5 at 18:08 (stop), 0.6 at 18:24 (sell) and
# 0.5 at 18:25 (stop): five changes in 22 minutes. The house used a little less than
# its forecast, which put the spare back over 0.5 kWh each time. The planner had no
# record that the sale had already run down, so it restarted at the same bar.

import unittest
from datetime import date, timedelta

import flux_strategy as fs
import test_flux_strategy as T

LONDON = T.LONDON
DAY = (2026, 12, 4)


def _dull(hhmm, soc, **over):
    return T._inputs(hhmm, soc_pct=soc, day=DAY, pv=T._pv(date(*DAY), 0.0), **over)


def _soc_for_spare(hhmm, lo, hi):
    """The lowest SOC (0.05% steps) whose plan sells between lo and hi kWh."""
    soc = 10.0
    while soc < 100.0:
        d = fs.plan(_dull(hhmm, soc))
        if d.mode == fs.MODE_EXPORT and lo <= d.planned_kwh < hi:
            return soc, d
        soc += 0.05
    raise AssertionError(f"no SOC sells between {lo} and {hi} kWh")


def _at(hhmm, day=DAY):
    return fs._wall(LONDON, date(*day), fs.time(*hhmm))


class RestartBar(unittest.TestCase):

    def test_bar_is_above_the_trade_size(self):
        self.assertGreater(fs.MIN_RESTART_KWH, fs.MIN_TRADE_KWH)

    def test_first_sale_of_the_peak_uses_the_trade_size(self):
        soc, d = _soc_for_spare((18, 4), fs.MIN_TRADE_KWH, fs.MIN_RESTART_KWH)
        self.assertEqual(d.mode, fs.MODE_EXPORT)
        self.assertFalse(d.sale_tail)

    def test_small_spare_after_a_pause_does_not_restart(self):
        soc, _ = _soc_for_spare((18, 4), fs.MIN_TRADE_KWH, fs.MIN_RESTART_KWH)
        d = fs.plan(_dull((18, 4), soc, sale_paused_at=_at((18, 3))))
        self.assertEqual(d.mode, fs.MODE_SUPPLY_HOUSE)
        self.assertTrue(d.sale_tail)
        self.assertIn("1.0 kWh", d.reason)

    def test_large_spare_after_a_pause_restarts(self):
        soc, _ = _soc_for_spare((18, 4), fs.MIN_RESTART_KWH, 5.0)
        d = fs.plan(_dull((18, 4), soc, sale_paused_at=_at((18, 3))))
        self.assertEqual(d.mode, fs.MODE_EXPORT)

    def test_yesterdays_pause_does_not_count(self):
        soc, _ = _soc_for_spare((18, 4), fs.MIN_TRADE_KWH, fs.MIN_RESTART_KWH)
        yesterday = _at((18, 3)) - timedelta(days=1)
        d = fs.plan(_dull((18, 4), soc, sale_paused_at=yesterday))
        self.assertEqual(d.mode, fs.MODE_EXPORT)

    def test_a_pause_before_the_peak_does_not_count(self):
        soc, _ = _soc_for_spare((16, 5), fs.MIN_TRADE_KWH, fs.MIN_RESTART_KWH)
        d = fs.plan(_dull((16, 5), soc, sale_paused_at=_at((15, 50))))
        self.assertEqual(d.mode, fs.MODE_EXPORT)

    def test_the_stop_itself_is_marked(self):
        soc, _ = _soc_for_spare((18, 4), fs.MIN_TRADE_KWH, fs.MIN_RESTART_KWH)
        d = fs.plan(_dull((18, 4), soc - 1.0))
        self.assertEqual(d.mode, fs.MODE_SUPPLY_HOUSE)
        self.assertTrue(d.sale_tail)
        self.assertIn("too little to be worth selling", d.reason)

    def test_nothing_spare_is_not_a_tail(self):
        d = fs.plan(_dull((18, 4), 12.0))
        self.assertFalse(d.sale_tail)


class DullEveningDoesNotFlip(unittest.TestCase):
    """The 04-12 pattern replayed: the house uses 30% less than forecast, so the
    spare creeps back over the trade size after each stop. The caller records the
    pause the way plugin_flux does."""

    def test_mode_changes_are_bounded(self):
        cap, eta = 35.04, 0.94 ** 0.5
        soc, _ = _soc_for_spare((18, 0), 1.2, 1.6)
        t, end = _at((18, 0)), _at((19, 0))
        paused_at, prev, changes, modes = None, None, 0, []
        h = 30 / 3600
        house_kw = 0.7 * 22.0 / 24.0     # T._profile() is about 22 kWh a day
        while t < end:
            d = fs.plan(_dull((18, 0), soc, now=t, sale_paused_at=paused_at))
            if d.sale_tail:
                paused_at = t
            if d.mode != prev:
                changes += 1
                modes.append(f"{t.astimezone(LONDON):%H:%M:%S} {d.mode}")
                prev = d.mode
            if d.mode == fs.MODE_EXPORT:
                if soc > d.discharge_cutoff_pct:
                    soc -= 4.0 * h / eta / cap * 100
            else:
                soc -= house_kw * h / eta / cap * 100
            t += timedelta(seconds=30)
        self.assertLessEqual(changes, 2, "\n".join(modes[:12]))


if __name__ == "__main__":
    unittest.main()
