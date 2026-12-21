#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_storm_meteoalarm_unreadable.py
# Description: MeteoAlarm giving no answer while the Met Office answers is one
#              ordinary line, then a Warning only after STORM_MA_WARN_AFTER checks
#              in a row (5.152.4). A real disagreement still warns once per pair.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        15-12-2026
# Version:     1.0

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))
import test_away_profile   # noqa: E402,F401   its stand-in for indigo, if this file runs alone
import plugin   # noqa: E402


class TestMeteoAlarmUnreadable(unittest.TestCase):

    def _p(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p._state_lock = threading.RLock()
        p.pluginPrefs = {"siteLocationName": "Home", "metOfficeRegion": "North East England"}
        p.store       = {"storm_level": "none", "storm_alerted_level": "none"}
        p._apply_storm_result = MagicMock()
        return p

    def _check(self, p, ma, mo):
        with patch.object(plugin, "SITE_LATITUDE", 54.9), \
             patch.object(plugin, "SITE_LONGITUDE", -1.8), \
             patch.object(plugin, "check_storm_level", lambda *a, **k: ma), \
             patch.object(plugin, "check_met_office_level", lambda *a, **k: mo), \
             patch.object(plugin, "log") as log:
            p._check_storm_watch()
        return [(c.args[0], c.kwargs.get("level")) for c in log.call_args_list]

    def test_one_unreadable_check_is_an_ordinary_line_not_a_disagreement(self):
        p = self._p()
        lines = self._check(p, (None, "feed down"), ("none", "no warnings"))
        self.assertEqual(len(lines), 1)
        self.assertIn("could not be read", lines[0][0])
        self.assertNotIn("disagree", lines[0][0])
        self.assertIsNone(lines[0][1], "not a Warning")

    def test_the_next_unreadable_checks_say_nothing(self):
        p = self._p()
        self._check(p, (None, "feed down"), ("none", "ok"))
        for _ in range(plugin.STORM_MA_WARN_AFTER - 2):
            self.assertEqual(self._check(p, (None, "feed down"), ("none", "ok")), [])

    def test_it_warns_once_after_the_limit_and_then_stops(self):
        p = self._p()
        seen = []
        for _ in range(plugin.STORM_MA_WARN_AFTER + 3):
            seen += self._check(p, (None, "feed down"), ("none", "ok"))
        warned = [m for m, lvl in seen if lvl == "WARNING"]
        self.assertEqual(len(warned), 1)
        self.assertIn(f"{plugin.STORM_MA_WARN_AFTER} checks in a row", warned[0])

    def test_a_good_reading_resets_the_count(self):
        p = self._p()
        self._check(p, (None, "feed down"), ("none", "ok"))
        self._check(p, ("none", "ok"), ("none", "ok"))
        self.assertEqual(p.store["storm_ma_unreadable_run"], 0)
        lines = self._check(p, (None, "feed down"), ("none", "ok"))
        self.assertEqual(len(lines), 1, "a new run starts with its one ordinary line")

    def test_a_real_disagreement_still_warns_once_per_pair(self):
        p = self._p()
        first = self._check(p, ("none", "ok"), ("amber", "wind"))
        again = self._check(p, ("none", "ok"), ("amber", "wind"))
        self.assertEqual([lvl for _, lvl in first], ["WARNING"])
        self.assertIn("disagree", first[0][0])
        self.assertEqual(again, [])

    def test_the_level_is_still_set_from_the_met_office_alone(self):
        p = self._p()
        self._check(p, (None, "feed down"), ("amber", "wind"))
        level = p._apply_storm_result.call_args.args[0]
        self.assertEqual(level, "amber")


if __name__ == "__main__":
    unittest.main()
