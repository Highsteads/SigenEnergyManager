#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_power_cut_hold_restart.py
# Description: The four-hour export hold after a power cut, across an unclean restart.
#              The time the grid came back is kept twice: in the preferences, which reach
#              disk only at a clean stop, and in accumulators.json, written at once. After
#              a second cut and a crash the two disagree, and the newer one must win.
# Author:      CliveS & Claude Opus 5.6
# Date:        28-12-2026
# Version:     1.0

import json
import os
import sys
import threading
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import _tmpdirs

_ind = types.ModuleType("indigo")


class _PB:
    class StopThread(Exception):
        pass

    def __init__(self, *a, **k):
        pass


_ind.PluginBase = _PB
_ind.Dict = dict
_ind.List = list
for _a in ("kStateImageSel", "server", "devices", "variables", "variable",
           "kDeviceAction", "activePlugin", "trigger"):
    setattr(_ind, _a, MagicMock())
sys.modules.setdefault("indigo", _ind)

_pm = MagicMock()
sys.modules.setdefault("pymodbus", _pm)
sys.modules.setdefault("pymodbus.client", _pm.client)
sys.modules.setdefault("pymodbus.exceptions", _pm.exceptions)
sys.modules.setdefault("requests", MagicMock())

import plugin              # noqa: E402

LONDON = ZoneInfo("Europe/London")
# Summer, winter, and twenty minutes either side of each clock change (1am UTC).
NOWS = {
    "summer":      datetime(2026, 7, 26, 14, 0, tzinfo=LONDON),
    "winter":      datetime(2026, 12, 27, 14, 0, tzinfo=LONDON),
    "clocks back": datetime(2026, 10, 25, 1, 10, tzinfo=timezone.utc),
    "clocks on":   datetime(2026, 3, 29, 1, 10, tzinfo=timezone.utc),
}


def _clock(now):
    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    return patch.object(plugin, "datetime", _Frozen)


def _plugin(folder, prefs):
    p = plugin.Plugin.__new__(plugin.Plugin)
    p.logger              = MagicMock()
    p.pluginPrefs         = dict({"exportEnabled": True}, **prefs)
    p.store               = {
        "pv_daily_kwh": 0.0, "grid_import_daily_kwh": 0.0, "grid_export_daily_kwh": 0.0,
        "home_daily_kwh": 0.0, "peak_soc": 0.0, "min_soc": 100.0,
        "today_date": "2026-01-01", "pv_lifetime_start_kwh": None,
        "import_lifetime_start_kwh": None, "export_lifetime_start_kwh": None,
        "power_cut_events": [],
    }
    p._state_lock         = threading.RLock()
    p._save_home_profile  = MagicMock()
    p._trigger_event      = MagicMock()
    p.savePluginPrefs     = MagicMock()
    p._get_data_dir       = lambda: folder
    return p


class _Case(unittest.TestCase):

    def setUp(self):
        self.folder = _tmpdirs.mkdtemp()
        self.path   = os.path.join(self.folder, "accumulators.json")
        self.logged = patch.object(plugin, "log").start()
        self.addCleanup(patch.stopall)

    def _restart(self, now, pref, saved, disk=None):
        """The plugin as it is after a start at `now` with these two copies on disk.
        `disk` receives the preferences each time they are written out."""
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"power_restored_time": saved}, fh)
        p = _plugin(self.folder, {"powerRestoredTime": pref})
        if disk is not None:
            p.savePluginPrefs = lambda: disk.update(p.pluginPrefs)
        with _clock(now):
            p._load_accumulators()
        p.logger.warning.assert_not_called()
        return p

    def _held(self, p, now, soc=35.0):
        with _clock(now):
            return not p._resolve_export_lockout(soc)


class TestTheNewerRestoreTimeWins(_Case):

    def test_a_second_cut_then_a_crash_still_holds_export(self):
        for name, now in NOWS.items():
            with self.subTest(name):
                old = (now - timedelta(hours=48)).astimezone(timezone.utc).isoformat()
                new = (now - timedelta(minutes=20)).astimezone(timezone.utc).isoformat()
                p = self._restart(now, pref=old, saved=new)
                self.assertEqual(p.pluginPrefs["powerRestoredTime"], new)
                self.assertTrue(self._held(p, now))
                with _clock(now):
                    self.assertEqual(p._flux_other_owner(), plugin.FLUX_OWNER_POWER_CUT)
                # Four real hours from the restore, whatever the wall clock does.
                self.assertTrue(self._held(p, now + timedelta(hours=3, minutes=39)))
                self.assertFalse(self._held(p, now + timedelta(hours=3, minutes=41)))

    def test_the_time_chosen_is_written_back_and_survives_a_second_crash(self):
        now = NOWS["winter"]
        old = (now - timedelta(hours=48)).isoformat()
        new = (now - timedelta(minutes=20)).isoformat()
        p = self._restart(now, pref=old, saved=new)
        with _clock(now):
            p._save_accumulators_locked(self.path)
        with open(self.path, encoding="utf-8") as fh:
            saved = json.load(fh)["power_restored_time"]
        self.assertEqual(saved, new)
        again = self._restart(now, pref=old, saved=saved)      # prefs never reached disk
        self.assertTrue(self._held(again, now))

    def test_a_newer_preference_is_kept(self):
        now = NOWS["winter"]
        new = (now - timedelta(minutes=20)).isoformat()
        p = self._restart(now, pref=new, saved=(now - timedelta(hours=48)).isoformat())
        self.assertEqual(p.pluginPrefs["powerRestoredTime"], new)
        self.assertTrue(self._held(p, now))

    def test_times_are_compared_as_moments_not_as_text(self):
        """13:50+01:00 is before 13:40+00:00, though it reads later. A time with no
        zone is UTC, as the hold itself reads it."""
        now = datetime(2026, 7, 26, 14, 0, tzinfo=timezone.utc)
        self.assertEqual(
            self._restart(now, pref="2026-07-26T13:50:00+01:00",
                          saved="2026-07-26T13:40:00+00:00").pluginPrefs["powerRestoredTime"],
            "2026-07-26T13:40:00+00:00")
        self.assertEqual(
            self._restart(now, pref="2026-07-26T13:50:00+01:00",
                          saved="2026-07-26T13:40:00").pluginPrefs["powerRestoredTime"],
            "2026-07-26T13:40:00")


class TestBadValues(_Case):

    def test_a_bad_preference_does_not_hide_a_good_record(self):
        now  = NOWS["winter"]
        good = (now - timedelta(minutes=20)).isoformat()
        for bad in ("", None, "not-a-date", 12345):
            with self.subTest(bad=bad):
                p = self._restart(now, pref=bad, saved=good)
                self.assertEqual(p.pluginPrefs["powerRestoredTime"], good)
                self.assertTrue(self._held(p, now))

    def test_a_bad_record_does_not_replace_a_good_preference(self):
        now  = NOWS["winter"]
        good = (now - timedelta(minutes=20)).isoformat()
        for bad in ("", None, "not-a-date", 12345):
            with self.subTest(bad=bad):
                p = self._restart(now, pref=good, saved=bad)
                self.assertEqual(p.pluginPrefs["powerRestoredTime"], good)
                self.assertTrue(self._held(p, now))

    def test_two_bad_values_leave_no_hold_and_say_so(self):
        now = NOWS["winter"]
        p = self._restart(now, pref="not-a-date", saved="nor-is-this")
        self.assertEqual(p.pluginPrefs["powerRestoredTime"], "")
        self.assertFalse(self._held(p, now))
        self.assertEqual(self.logged.call_count, 2)

    def test_a_bad_field_elsewhere_in_the_file_does_not_lose_the_hold(self):
        now = NOWS["winter"]
        new = (now - timedelta(minutes=20)).isoformat()
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"saving_sessions_notified": 5, "power_restored_time": new}, fh)
        p = _plugin(self.folder, {"powerRestoredTime": (now - timedelta(hours=48)).isoformat()})
        with _clock(now):
            p._load_accumulators()
        self.assertEqual(p.pluginPrefs["powerRestoredTime"], new)
        self.assertTrue(self._held(p, now))

    def test_no_cut_ever_is_quiet(self):
        now = NOWS["winter"]
        p = self._restart(now, pref="", saved="")
        self.assertFalse(self._held(p, now))
        self.logged.assert_not_called()
        p._trigger_event.assert_not_called()

    def test_a_hold_long_over_is_not_announced_as_cleared_again(self):
        now = NOWS["winter"]
        p = self._restart(now, pref=(now - timedelta(hours=72)).isoformat(),
                          saved=(now - timedelta(hours=30)).isoformat())
        self.assertFalse(self._held(p, now))
        p._trigger_event.assert_not_called()


class TestATimeAheadOfTheClock(_Case):
    """The Mac can start with its clock behind. A restore time still to come counts as
    now: four hours from this start, once, however far ahead it was."""

    def _pairs(self, now):
        good = (now - timedelta(minutes=20)).isoformat()
        for ahead in (timedelta(minutes=5), timedelta(days=2), timedelta(days=9000)):
            future = (now + ahead).isoformat()
            for pref, saved in ((future, good), (good, future), (future, future),
                                (future, ""), ("", future),
                                (future, "not-a-date"), ("not-a-date", future)):
                yield pref, saved

    def test_it_holds_for_four_hours_from_this_start(self):
        for name, now in NOWS.items():
            for pref, saved in self._pairs(now):
                with self.subTest(name, pref=pref, saved=saved):
                    p = self._restart(now, pref=pref, saved=saved)
                    self.assertTrue(self._held(p, now))
                    self.assertTrue(self._held(p, now + timedelta(hours=3, minutes=59)))
                    self.assertFalse(self._held(p, now + timedelta(hours=4, minutes=1)))

    def test_a_restart_does_not_start_the_four_hours_again(self):
        """Both copies are on disk before the start is over, so even a crash straight
        after it finds the time of the first start in each."""
        now = NOWS["winter"]
        for pref, saved in self._pairs(now):
            with self.subTest(pref=pref, saved=saved):
                disk = {}
                self._restart(now, pref=pref, saved=saved, disk=disk)
                with open(self.path, encoding="utf-8") as fh:
                    on_file = json.load(fh)["power_restored_time"]
                on_pref = disk.get("powerRestoredTime", pref)
                self.assertEqual(datetime.fromisoformat(on_file), now)
                self.assertEqual(datetime.fromisoformat(on_pref), now)
                later = now + timedelta(hours=3)
                p = self._restart(later, pref=on_pref, saved=on_file)
                self.assertTrue(self._held(p, later))
                self.assertFalse(self._held(p, now + timedelta(hours=4, minutes=1)))

    def test_writing_it_down_keeps_the_rest_of_the_file(self):
        now = NOWS["winter"]
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"power_restored_time": (now + timedelta(days=2)).isoformat(),
                       "storm_level": "amber", "unknown_to_us": [1, 2]}, fh)
        p = _plugin(self.folder, {"powerRestoredTime": ""})
        with _clock(now):
            p._load_accumulators()
        with open(self.path, encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual((saved["storm_level"], saved["unknown_to_us"]), ("amber", [1, 2]))
        self.assertEqual(p.store["storm_level"], "amber")

    def test_a_write_that_fails_costs_neither_the_hold_nor_the_rest_of_the_load(self):
        now = NOWS["winter"]
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"power_restored_time": (now + timedelta(days=2)).isoformat(),
                       "storm_level": "amber"}, fh)
        p = _plugin(self.folder, {"powerRestoredTime": ""})
        with _clock(now), patch.object(plugin, "_atomic_write_json", side_effect=OSError("full")):
            p._load_accumulators()
        self.assertTrue(self._held(p, now))
        self.assertEqual(p.store["storm_level"], "amber")


if __name__ == "__main__":
    unittest.main()
