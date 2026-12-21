#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plan_after_a_restart.py
# Description: The plan ahead is kept across a restart (5.153.2). The real refresh, the
#              real planner and the real inputs, with both clocks pinned: one plugin
#              makes a plan, a second one starts on the same folder without prices.
# Author:      CliveS & Claude Opus 5.6
# Date:        21-12-2026 23:20
# Version:     1.1 (a plugin built and started by its own code on the last run's files)
#
# 21-12-2026: restarted at 19:43:39, the plugin wrote "No plan" at 19:45:03 over a plan
# made at 19:41:31, and had a new one at 19:45:27. The prices in this file are the
# supervisor tests' own made-up Flux day, not readings.

import contextlib
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import test_flux_supervisor as SUP
import test_forward_plan as FP
import test_review_2026_12_06_tick as TICK
import plugin

UNREAD = "no Flux prices have been read since the plugin started"


@contextlib.contextmanager
def _clock(at):
    """Both of plugin.py's clocks held at `at`."""
    real_time = plugin.time

    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz or timezone.utc)

    class _Time:
        def __getattr__(self, name):
            return getattr(real_time, name)

        @staticmethod
        def time():
            return at.timestamp()

    with patch.object(plugin, "datetime", _Now), patch.object(plugin, "time", _Time()):
        yield


class _Case(SUP._FluxCase):

    HHMM = (10, 10)

    def _first_run(self, owner=""):
        """(plugin, when): a plugin that has made a plan and published it."""
        p, when = self._at(self.HHMM, soc=60.0)
        p.store["flux_owner_reason"] = owner
        self._pass(p, when)
        self.assertTrue(p.get_dashboard_plan()["available"])
        self.assertEqual(p.get_dashboard_plan()["heldBecause"], "")
        return p, when

    def _pass(self, p, at):
        """One plan pass at `at`, on a reading taken a second before."""
        p.latest_inverter_data["_read_at"] = at.timestamp() - 1
        with _clock(at):
            p._forward_plan_refresh()
        return p.get_dashboard_plan()

    def _restarted(self, p, at, restore=True):
        """A new process on the same folder at `at`: the account proof is restored
        from accumulators.json as the plugin does it, the prices are not."""
        q, _ = self._at(self.HHMM, soc=60.0)
        q.data_dir = p.data_dir
        q.store["flux_account_evidence"] = dict(p.store["flux_account_evidence"])
        for key in ("flux_import_slots", "flux_export_slots", "flux_rates_at"):
            q.store.pop(key)
        q.dev = FP._Device(FP.PLAN_STATES)
        q._find_device = lambda type_id: q.dev if type_id == "batteryManager" else None
        if restore:
            with _clock(at):
                q._forward_plan_restore()
        return q

    @staticmethod
    def _prices_arrive(q, p, at):
        for key in ("flux_import_slots", "flux_export_slots"):
            q.store[key] = p.store[key]
        q.store["flux_rates_at"] = at.timestamp()

    @staticmethod
    def _path(p):
        return os.path.join(p.data_dir, plugin.FORWARD_PLAN_FILE)

    def _file(self, p):
        with open(self._path(p), encoding="utf-8") as fh:
            return json.load(fh)


class TestTheLastPlanStaysOnShow(_Case):

    def test_the_fault_without_the_restore_the_first_pass_wipes_a_good_plan(self):
        """What happened at 19:45:03: the control arm, so the next test can fail."""
        p, when = self._first_run()
        q = self._restarted(p, when + timedelta(minutes=2), restore=False)
        out = self._pass(q, when + timedelta(minutes=3, seconds=30))
        self.assertFalse(out["available"])
        self.assertFalse(self._file(q)["available"])
        self.assertTrue(q.dev.states["planSummary"].startswith("No plan: "))

    def test_from_the_start_through_the_first_pass_to_a_new_plan(self):
        p, when = self._first_run()
        made = p.get_dashboard_plan()
        start = when + timedelta(minutes=2)
        q = self._restarted(p, start)

        out = q.get_dashboard_plan()                     # at once, before any pass
        self.assertTrue(out["available"])
        self.assertEqual(out["madeAt"], made["madeAt"])
        self.assertEqual(out["slots"], json.loads(json.dumps(made["slots"])))
        self.assertEqual(out["heldBecause"], "the plugin has just restarted")
        self.assertEqual(self._file(q), out)             # the file says the same
        self.assertEqual(q._forward_plan_wait(), plugin.FORWARD_PLAN_RETRY)
        self.assertEqual(q.dev.writes, [])               # the states still carry it

        out = self._pass(q, start + timedelta(seconds=84))   # no prices yet
        self.assertTrue(out["available"])
        self.assertEqual(out["madeAt"], made["madeAt"])
        self.assertEqual(out["heldBecause"], UNREAD)
        self.assertEqual(out["headline"], made["headline"])
        self.assertTrue(self._file(q)["available"])
        self.assertEqual(q.dev.states["planSummary"], made["headline"])
        self.assertEqual(q._forward_plan_wait(), plugin.FORWARD_PLAN_RETRY)

        self._prices_arrive(q, p, start + timedelta(seconds=95))
        out = self._pass(q, start + timedelta(seconds=114))
        self.assertTrue(out["available"])
        self.assertEqual(out["heldBecause"], "")
        self.assertGreater(out["madeAt"], made["madeAt"])
        self.assertEqual(q._forward_plan_wait(), plugin.FORWARD_PLAN_INTERVAL)

    def test_its_age_counts_from_when_it_was_made_not_from_the_restart(self):
        p, when = self._first_run()
        q = self._restarted(p, when + timedelta(minutes=29))
        self.assertTrue(q.get_dashboard_plan()["available"])
        out = self._pass(q, when + timedelta(minutes=30))
        self.assertTrue(out["available"])
        out = self._pass(q, when + timedelta(minutes=30, seconds=1))
        self.assertFalse(out["available"])
        self.assertEqual(out["stopped"], UNREAD)
        self.assertEqual(out["headline"], f"No plan: {UNREAD}.")

    def test_only_a_plan_up_to_half_an_hour_old_is_read_back(self):
        p, when = self._first_run()
        for minutes, seconds, kept in ((0, 0, True), (30, 0, True), (30, 1, False),
                                       (600, 0, False), (0, -1, False), (-60, 0, False)):
            q = self._restarted(p, when + timedelta(minutes=minutes, seconds=seconds))
            self.assertEqual(q.get_dashboard_plan()["available"], kept, (minutes, seconds))

    def test_a_second_restart_does_not_make_it_younger(self):
        p, when = self._first_run()
        q = self._restarted(p, when + timedelta(minutes=20))
        r = self._restarted(q, when + timedelta(minutes=29))
        self.assertEqual(r.get_dashboard_plan()["madeAt"], p.get_dashboard_plan()["madeAt"])
        self.assertFalse(self._restarted(r, when + timedelta(minutes=31))
                         .get_dashboard_plan()["available"])

    def test_a_house_that_has_left_flux_loses_it_at_the_first_pass(self):
        p, when = self._first_run()
        q = self._restarted(p, when + timedelta(minutes=2))
        self.assertTrue(q.get_dashboard_plan()["available"])
        q.store["flux_account_evidence"] = SUP._evidence(
            import_key="tracker", fetched_at=when.timestamp())
        self.assertFalse(self._pass(q, when + timedelta(minutes=3))["available"])

    def test_switched_off_or_not_commissioned_nothing_is_read_back(self):
        p, when = self._first_run()
        before = self._file(p)
        for switch in ("fluxEnabled", "fluxCommissioned"):
            q = self._restarted(p, when + timedelta(minutes=2), restore=False)
            q.pluginPrefs[switch] = False
            with _clock(when + timedelta(minutes=2)):
                q._forward_plan_restore()
            self.assertFalse(q.get_dashboard_plan()["available"], switch)
            self.assertEqual(self._file(p), before)


class TestWhoHadTheInverter(_Case):

    AXLE = "an Axle event is running"

    def _pair(self, before, after):
        """(saved, first pass) with `before` holding the inverter, then `after`."""
        p, when = self._first_run(owner=before)
        q = self._restarted(p, when + timedelta(minutes=2))
        saved = q.get_dashboard_plan()
        q.store["flux_owner_reason"] = after
        return p, saved, self._pass(q, when + timedelta(minutes=3))

    def test_words_for_an_event_that_has_ended_do_not_stay(self):
        plain, _ = self._first_run()
        plain = plain.get_dashboard_plan()
        _p, saved, out = self._pair(self.AXLE, "")
        self.assertEqual(saved["standingAside"], self.AXLE)      # as it was left
        self.assertTrue(saved["headline"].startswith("Standing aside for now: "))
        self.assertEqual(out["standingAside"], "")
        self.assertEqual(out["headline"], plain["headline"])
        self.assertEqual(out["sentences"], plain["sentences"])

    def test_an_event_still_running_is_said_once(self):
        _p, _saved, out = self._pair(self.AXLE, self.AXLE)
        self.assertEqual(out["headline"].count("Standing aside for now"), 1)
        self.assertEqual(sum("standing aside" in s for s in out["sentences"]), 1)

    def test_a_different_owner_replaces_the_first(self):
        _p, _saved, out = self._pair(self.AXLE, "a Happy Hour free import")
        self.assertIn("a Happy Hour free import", out["headline"])
        self.assertNotIn("Axle", " ".join([out["headline"]] + out["sentences"]))

    def test_the_words_come_off_exactly_as_they_went_on(self):
        words = ("Selling until 7pm. Lowest 20%.", ["One.", "Two.", "Three."])
        for owner in ("", "an Axle event is running", "a: b. Then: c"):
            payload = {}
            plugin.Plugin._forward_plan_aside(payload, words, owner)
            self.assertEqual(plugin.Plugin._forward_plan_own_words(payload), words, owner)

    def test_words_that_cannot_be_taken_off_mean_no_plan_is_read_back(self):
        """A file whose words this version did not write is not patched up."""
        p, when = self._first_run(owner=self.AXLE)
        good = self._file(p)
        for change in ({"headline": "Something else"},
                       {"sentences": ["No sentence about who has it."]}):
            with open(self._path(p), "w", encoding="utf-8") as fh:
                json.dump({**good, **change}, fh)
            q = self._restarted(p, when + timedelta(minutes=1))
            self.assertFalse(q.get_dashboard_plan()["available"], change)


class TestAFileThatIsNotAPlan(_Case):

    def test_nothing_is_read_back_and_nothing_raises(self):
        p, when = self._first_run()
        good = self._file(p)
        at = when + timedelta(minutes=1)
        q = self._restarted(p, at)
        self.assertTrue(q.get_dashboard_plan()["available"])      # the good one is
        none = plugin.Plugin._forward_plan_none("the inverter has not been read yet")
        without = {k: v for k, v in good.items() if k != "madeAt"}
        broken = [none, without, [], "plan", 5, None, {},
                  {**good, "version": 2}, {**good, "available": "yes"},
                  {**good, "available": 1}, {**good, "slots": []},
                  {**good, "slots": "all of them"}, {**good, "summary": None},
                  {**good, "madeAt": 1789550000}, {**good, "madeAt": "yesterday"},
                  {**good, "madeAt": good["madeAt"].replace("Z", "")},
                  {**good, "sentences": None}]
        for bad in broken:
            with open(self._path(p), "w", encoding="utf-8") as fh:
                json.dump(bad, fh)
            q = self._restarted(p, at)
            self.assertIn("not been worked out yet", q.get_dashboard_plan()["stopped"],
                          repr(bad)[:90])
            self.assertEqual(self._file(p), bad, "a file that is not used is left alone")
            q.logger.warning.assert_not_called()
            q.logger.error.assert_not_called()
        for text in ("", "{", "\x00\x01"):
            with open(self._path(p), "w", encoding="utf-8") as fh:
                fh.write(text)
            self.assertFalse(self._restarted(p, at).get_dashboard_plan()["available"])
        os.remove(self._path(p))
        q = self._restarted(p, at)
        self.assertFalse(q.get_dashboard_plan()["available"])
        q.logger.debug.assert_not_called()               # a first start is not news


class TestTheReasonBeforeThePricesAreRead(_Case):
    """The page said "Octopus has published no Flux import prices at all" when the
    plugin had not asked yet."""

    def _why(self, **store):
        p, when = self._at(self.HHMM, soc=60.0)
        for key in ("flux_import_slots", "flux_export_slots"):
            p.store.pop(key)
        p.store.update(store)
        return self._pass(p, when)["stopped"]

    def test_not_read_yet_is_not_octopus_publishing_nothing(self):
        self.assertEqual(self._why(flux_rates_at=0.0), UNREAD)
        self.assertEqual(self._why(flux_rates_at=None), UNREAD)

    def test_read_and_empty_is(self):
        self.assertEqual(self._why(), "Octopus has published no Flux import prices at all")


class TestStartUpReadsItBack(TICK.TestStartupStepsAreIndependent):

    # The parent's own tests are not repeated here.
    test_a_step_that_raises_does_not_stop_the_steps_after_it = None
    test_a_log_file_that_cannot_be_opened_does_not_stop_the_start = None
    test_one_bad_device_does_not_stop_the_others = None
    test_a_clean_start_logs_no_error = None

    def test_the_plan_is_back_before_the_web_page_starts(self):
        """The real startup(), with every other step stubbed."""
        p, seen = self.p, []
        shown = {"available": False}
        p._forward_plan_restore = lambda: shown.update(available=True)

        def page(*_a, **_k):
            seen.append(dict(shown))
            return MagicMock()
        for name in TICK.STARTUP_STEPS:
            if name != "_forward_plan_restore":
                setattr(p, name, MagicMock(name=name))
        p.forecast, p.pluginVersion, p.pluginPrefs = None, "0.0", {}
        with patch.object(plugin, "_ensure_plugin_log", MagicMock()), \
                patch.object(plugin, "WebDashboard", page), \
                TICK.DL._indigo_with(devices=TICK.DL._Devices(), variables=TICK.DL._Vars()):
            p.startup()
        self.assertEqual(seen, [{"available": True}])


class TestAPluginStartedByItsOwnCode(_Case, TICK._RealPlugin):
    """The real __init__ and the real startup() on the files the last run left, with
    only the steps that need the house or the network taken out.

    The first pass keeps an old plan only for a house proven to be on Flux, and that
    proof comes back from accumulators.json. Were it read back after the first pass,
    or not at all, "No plan" would go over the restored plan as before."""

    def _started(self, at, proof=True):
        """(plugin, what the plan page had when it started, the plan as it was made)
        from a start at `at`. The last run's files are written by the plugin itself."""
        p, _when = self._first_run()
        os.replace(self._path(p), os.path.join(self.dd, plugin.FORWARD_PLAN_FILE))
        if proof:
            self.p.store["flux_account_evidence"] = p.store["flux_account_evidence"]
        self.p._save_accumulators()                      # as the last run left it
        shown = []
        with _clock(at), \
                patch.object(plugin.Plugin, "pluginPrefs", SUP._flux_prefs(), create=True), \
                patch.object(plugin, "WebDashboard",
                             lambda *_a, **_k: shown.append(q.get_dashboard_plan()) or MagicMock()), \
                TICK.DL._indigo_with(devices=TICK.DL._Devices(), variables=TICK.DL._Vars()):
            q = plugin.Plugin("com.example.test", "Test", "0.0", {})
            q.pluginVersion, q.forecast = "0.0", None
            for name in TICK.STARTUP_STEPS:
                if name != "_forward_plan_restore":
                    setattr(q, name, MagicMock(name=name))
            q.startup()
        q.pluginPrefs = SUP._flux_prefs()
        q.logger.error.assert_not_called()
        q._find_device = lambda type_id: None
        q.latest_inverter_data = dict(p.latest_inverter_data)
        self.assertEqual(len(shown), 1)
        return q, shown[0], p.get_dashboard_plan()

    def test_the_plan_is_there_when_the_page_starts_and_after_the_first_pass(self):
        start = self._at(self.HHMM)[1] + timedelta(minutes=2)
        q, shown, made = self._started(start)
        self.assertTrue(shown["available"])
        self.assertEqual((shown["madeAt"], shown["headline"], shown["heldBecause"]),
                         (made["madeAt"], made["headline"], "the plugin has just restarted"))
        out = self._pass(q, start + timedelta(seconds=84))
        self.assertTrue(out["available"], out["stopped"])
        self.assertEqual((out["madeAt"], out["heldBecause"]), (made["madeAt"], UNREAD))

    def test_without_the_proof_on_disk_the_first_pass_wipes_it(self):
        """The control arm: the test above can fail."""
        start = self._at(self.HHMM)[1] + timedelta(minutes=2)
        q, shown, _made = self._started(start, proof=False)
        self.assertTrue(shown["available"])
        self.assertFalse(self._pass(q, start + timedelta(seconds=84))["available"])


if __name__ == "__main__":
    unittest.main()
