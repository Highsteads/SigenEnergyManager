#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_restart_inside_the_peak.py
# Description: Pins the two faults seen when the plugin was restarted at 18:34 on
#              21-12-2026, inside the Flux peak: the stopped-sale stamp was lost,
#              so the sale started again at 0.5 kWh, and the plan ahead read
#              "No plan" for five minutes because its first pass beat the prices.
# Author:      CliveS & Claude Fable 5.2
# Date:        21-12-2026 19:40
# Version:     1.0

import collections
import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))

import test_review_2026_12_06_decisions as REVIEW      # noqa: E402  (the evening's SOC finder)
import test_review_2026_12_06_tick as TICK             # noqa: E402  (the real tick, stages stubbed)
import plugin                                          # noqa: E402
import _plugin_source                                  # noqa: E402


def _really_save(p):
    """Write accumulators.json for real, as the plugin does."""
    p._get_data_dir = lambda: p.data_dir
    p.store = collections.defaultdict(float, p.store)   # the daily totals it also saves
    plugin.Plugin._save_accumulators(p)


def _saved(p):
    with open(os.path.join(p.data_dir, "accumulators.json"), encoding="utf-8") as fh:
        return json.load(fh)


class TestAStoppedSaleSurvivesARestart(REVIEW.TestARestartedSaleStopsAtTheTradeSizeAgain):

    # The parent's own three tests are not repeated here.
    test_the_whole_evening = None
    test_a_sale_planned_but_not_yet_on_the_inverter_keeps_the_bar = None
    test_running_the_house_does_not_clear_the_stamp = None

    def _stopped(self):
        """A plugin whose peak sale ran, then stopped as too small."""
        p, when = self._at(self.HHMM, soc=self.big)
        self._step(p, when, 0, self.big)
        d = self._step(p, when, 1, self.small)
        self.assertTrue(d.sale_tail)
        return p, when

    def _restarted(self, p, when, load=True):
        """A new process on the same data folder, as a restart makes."""
        q, _ = self._at(self.HHMM, soc=self.middle)
        q.data_dir = p.data_dir
        q._get_data_dir = lambda: p.data_dir
        self.assertIsNone(q.store.get("flux_sale_paused_at"))
        if load:
            q._load_accumulators()
        return q

    def test_the_fault_without_the_file_a_restart_sells_at_half_a_kilowatt_hour(self):
        """What happened at 18:35:58: the control arm, so the next test can fail."""
        p, when = self._stopped()
        _really_save(p)
        q = self._restarted(p, when, load=False)
        d = self._step(q, when, 2, self.middle)
        self.assertEqual(d.mode, self.fs.MODE_EXPORT)

    def test_after_a_restart_the_sale_still_needs_a_kilowatt_hour(self):
        p, when = self._stopped()
        _really_save(p)
        q = self._restarted(p, when)
        self.assertEqual(q.store["flux_sale_paused_at"], p.store["flux_sale_paused_at"])
        d = self._step(q, when, 2, self.middle)
        self.assertEqual(d.mode, self.fs.MODE_SUPPLY_HOUSE)
        self.assertIn("start selling again", d.reason)
        d = self._step(q, when, 3, self.big)             # and 1 kWh does restart it
        self.assertEqual(d.mode, self.fs.MODE_EXPORT)

    def test_it_is_saved_the_moment_the_sale_stops_and_the_moment_it_runs_again(self):
        p, when = self._at(self.HHMM, soc=self.big)
        p._save_accumulators = MagicMock()
        self._step(p, when, 0, self.big)                 # selling: nothing to save
        self.assertEqual(p._save_accumulators.call_count, 0)
        self._step(p, when, 1, self.small)               # stopped: saved at once
        self.assertEqual(p._save_accumulators.call_count, 1)
        self._step(p, when, 2, self.middle)              # still stopped: the stamp
        self._step(p, when, 3, self.small)               # moves, and is not re-saved
        self.assertEqual(p._save_accumulators.call_count, 1)
        self._step(p, when, 4, self.big)                 # running again: saved at once
        self.assertEqual(p._save_accumulators.call_count, 2)
        self._step(p, when, 5, self.big)
        self.assertEqual(p._save_accumulators.call_count, 2)

    def test_the_save_at_the_stop_writes_the_new_stamp_not_the_old_one(self):
        """The real save, run where the plugin runs it, then the file read."""
        p, when = self._at(self.HHMM, soc=self.big)
        p._get_data_dir = lambda: p.data_dir
        p.store = collections.defaultdict(float, p.store)
        p._save_accumulators = lambda: plugin.Plugin._save_accumulators(p)
        self._step(p, when, 0, self.big)
        self.assertFalse(os.path.exists(os.path.join(p.data_dir, "accumulators.json")))
        d = self._step(p, when, 1, self.small)           # stops: saved inside the pass
        self.assertEqual(datetime.fromisoformat(_saved(p)["flux_sale_paused_at"]),
                         d.decision_at)
        self._step(p, when, 2, self.big)                 # runs again: saved as no stop
        self.assertIsNone(_saved(p)["flux_sale_paused_at"])

    def test_a_save_that_fails_does_not_fault_the_pass(self):
        p, when = self._at(self.HHMM, soc=self.big)
        self._step(p, when, 0, self.big)
        p._save_accumulators = MagicMock(side_effect=OSError("disk full"))
        d = self._step(p, when, 1, self.small)
        self.assertEqual(d.mode, self.fs.MODE_SUPPLY_HOUSE)
        self.assertEqual(p.store["flux_sale_paused_at"], d.decision_at)
        self.assertEqual(p.store["flux_last_result"], "applied")
        said = [str(c.args[0]) for c in p.logger.warning.call_args_list]
        self.assertEqual(len([m for m in said if "could not be saved at once" in m]), 1, said)
        # Still stopped on the next pass: no second try, the five-minute save has it.
        self._step(p, when, 2, self.middle)
        self.assertEqual(p._save_accumulators.call_count, 1)

    def test_a_sale_that_is_running_again_is_saved_as_no_stop(self):
        p, when = self._stopped()
        _really_save(p)
        self.assertTrue(_saved(p)["flux_sale_paused_at"])
        self._step(p, when, 2, self.big)                 # restarted
        p.store.pop("flux_decision", None)
        _really_save(p)
        self.assertIsNone(_saved(p)["flux_sale_paused_at"])
        q = self._restarted(p, when)
        self.assertIsNone(q.store.get("flux_sale_paused_at"))

    def test_a_stop_on_a_later_day_is_saved_afresh(self):
        """Yesterday's stamp is still held when today's sale stops without having
        run first. The day has changed, so it is written at once."""
        p, when = self._at(self.HHMM, soc=self.small)
        p._save_accumulators = MagicMock()
        p.store["flux_sale_paused_at"] = when - timedelta(days=1)
        d = self._step(p, when, 0, self.small)
        self.assertTrue(d.sale_tail)
        self.assertEqual(p.store["flux_sale_paused_at"], d.decision_at)
        self.assertEqual(p._save_accumulators.call_count, 1)

    def test_yesterdays_stop_does_not_raise_todays_bar(self):
        p, when = self._stopped()
        p.store["flux_sale_paused_at"] = p.store["flux_sale_paused_at"] - timedelta(days=1)
        _really_save(p)
        q = self._restarted(p, when)
        self.assertIsNotNone(q.store["flux_sale_paused_at"])
        d = self._step(q, when, 2, self.middle)
        self.assertEqual(d.mode, self.fs.MODE_EXPORT,
                         "the first sale of a new peak starts at the trade size")

    def test_the_stamp_is_written_as_a_time_with_its_zone(self):
        p, when = self._stopped()
        _really_save(p)
        text = _saved(p)["flux_sale_paused_at"]
        back = datetime.fromisoformat(text)
        self.assertIsNotNone(back.tzinfo)
        self.assertEqual(back, p.store["flux_sale_paused_at"])

    def test_rubbish_in_the_file_is_no_stopped_sale(self):
        p, when = self._stopped()
        _really_save(p)
        path = os.path.join(p.data_dir, "accumulators.json")
        for bad in ("not a time", "2026-09-16T18:04:30", 1789, ["2026"], {"at": 1}, True, ""):
            data = _saved(p)
            data["flux_sale_paused_at"] = bad
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            data["storm_level"] = "amber"                 # read before the stamp
            data["saving_sessions_notified"] = ["after"]  # read after it
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            q = self._restarted(p, when)
            self.assertIsNone(q.store.get("flux_sale_paused_at"), repr(bad))
            self.assertEqual(q.store["storm_level"], "amber", repr(bad))
            self.assertEqual(q.store.get("saving_sessions_notified"), ["after"],
                             f"{bad!r} stopped the rest of the file loading")

    def test_a_file_from_before_this_was_kept_loads_as_before(self):
        p, when = self._stopped()
        _really_save(p)
        path = os.path.join(p.data_dir, "accumulators.json")
        data = _saved(p)
        del data["flux_sale_paused_at"]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        q = self._restarted(p, when)
        self.assertIsNone(q.store.get("flux_sale_paused_at"))

    def test_a_stamp_without_a_zone_is_never_written(self):
        p, when = self._stopped()
        p.store["flux_sale_paused_at"] = datetime(2026, 9, 16, 18, 4)
        self.assertIsNone(p._flux_sale_pause_text())
        p.store["flux_sale_paused_at"] = "18:04"
        self.assertIsNone(p._flux_sale_pause_text())


class TestThePlanAheadIsTriedAgainSoon(unittest.TestCase):
    """The first pass after a restart came eleven seconds before the prices, and
    "No plan: Octopus has published no Flux import prices at all" then stood for
    the five minutes to the next pass."""

    def setUp(self):
        self.p = plugin.Plugin.__new__(plugin.Plugin)

    def test_the_two_waits(self):
        self.assertEqual(plugin.FORWARD_PLAN_INTERVAL, 300)
        self.assertEqual(plugin.FORWARD_PLAN_RETRY, 30)

    def test_before_any_plan_it_is_the_short_wait(self):
        self.assertEqual(self.p._forward_plan_wait(), plugin.FORWARD_PLAN_RETRY)

    def test_with_no_plan_on_show_it_is_the_short_wait(self):
        self.p._forward_plan_payload = plugin.Plugin._forward_plan_none(
            "Octopus has published no Flux import prices at all")
        self.assertEqual(self.p._forward_plan_wait(), plugin.FORWARD_PLAN_RETRY)

    def test_with_a_fresh_plan_it_is_the_full_interval(self):
        self.p._forward_plan_payload = {"available": True, "heldBecause": ""}
        self.assertEqual(self.p._forward_plan_wait(), plugin.FORWARD_PLAN_INTERVAL)

    def test_an_older_plan_held_over_is_tried_again_soon(self):
        self.p._forward_plan_payload = {"available": True,
                                        "heldBecause": "the state of charge is unknown"}
        self.assertEqual(self.p._forward_plan_wait(), plugin.FORWARD_PLAN_RETRY)

    def test_something_that_is_not_a_plan_is_the_short_wait(self):
        for odd in (None, "plan", 5, []):
            self.p._forward_plan_payload = odd
            self.assertEqual(self.p._forward_plan_wait(), plugin.FORWARD_PLAN_RETRY, repr(odd))

    def test_the_tick_asks_for_the_wait(self):
        src = _plugin_source.plugin_source()
        self.assertIn('if now - self.store.get("last_forward_plan", 0.0) >= '
                      'self._forward_plan_wait():', src)
        self.assertNotIn('self.store.get("last_forward_plan", 0.0) >= FORWARD_PLAN_INTERVAL',
                         src)

    def test_the_real_refresh_moves_the_wait(self):
        """Through the refresh itself: none, then a plan, then held over."""
        import test_forward_plan as FP
        case = FP.TestThePluginPublishesIt("test_no_battery_manager_device_is_not_a_fault")
        case.setUp()
        p = case.p
        self.assertEqual(p._forward_plan_wait(), 30)
        case.inputs = FP._inputs((10, 10), None)          # no reading yet: no plan
        p._forward_plan_refresh()
        self.assertFalse(p.get_dashboard_plan()["available"])
        self.assertEqual(p._forward_plan_wait(), 30)
        case.inputs = FP._inputs((10, 10), 60.0)
        p._forward_plan_refresh()
        self.assertTrue(p.get_dashboard_plan()["available"])
        self.assertEqual(p._forward_plan_wait(), 300)
        case.inputs = FP._inputs((10, 10), None)          # the reading went away
        p._forward_plan_refresh()
        self.assertTrue(p.get_dashboard_plan()["heldBecause"])
        self.assertEqual(p._forward_plan_wait(), 30)


class TestTheTickItself(TICK._TickBase):
    """The real tick, ten seconds a pass, with the refresh stubbed."""

    NOW = TICK.NOW

    def setUp(self):
        super().setUp()
        self.p._forward_plan_refresh = MagicMock(name="_forward_plan_refresh")

    def _calls_over(self, seconds):
        """Seconds after NOW at which the refresh ran."""
        p, ran = self.p, []
        for t in range(0, seconds + 1, 10):
            before = p._forward_plan_refresh.call_count
            p._tick(self.NOW + t)
            if p._forward_plan_refresh.call_count > before:
                ran.append(t)
        return ran

    def test_with_no_plan_on_show_it_runs_every_half_minute(self):
        self.assertEqual(self._calls_over(120), [0, 30, 60, 90, 120])

    def test_with_a_fresh_plan_on_show_it_runs_every_five_minutes(self):
        self.p._forward_plan_payload = {"available": True, "heldBecause": ""}
        self.assertEqual(self._calls_over(610), [0, 300, 600])

    def test_the_first_plan_ends_the_short_wait(self):
        p = self.p

        def made():
            p._forward_plan_payload = {"available": True, "heldBecause": ""}
        ran = self._calls_over(30)                       # none yet: 0 and 30
        self.assertEqual(ran, [0, 30])
        p._forward_plan_refresh.side_effect = made
        p._tick(self.NOW + 60)                           # this pass makes a plan
        before = p._forward_plan_refresh.call_count
        for t in range(70, 360, 10):
            p._tick(self.NOW + t)
        self.assertEqual(p._forward_plan_refresh.call_count, before)
        p._tick(self.NOW + 360)
        self.assertEqual(p._forward_plan_refresh.call_count, before + 1)

    def test_a_pass_that_raises_with_no_plan_is_not_run_on_every_tick(self):
        """The fault the audit found: the stage declared 300 s and the test
        asked for 30, so the back-off left a raising pass due again at once
        (31 runs in five minutes, where the old code made 6)."""
        self.p._forward_plan_refresh.side_effect = RuntimeError("plan broke")
        self.assertEqual(self._calls_over(300), list(range(0, 301, 30)))

    def test_a_pass_that_raises_with_a_plan_on_show_waits_a_minute(self):
        self.p._forward_plan_payload = {"available": True, "heldBecause": ""}
        self.p._forward_plan_refresh.side_effect = RuntimeError("plan broke")
        self.assertEqual(self._calls_over(180), [0, 60, 120, 180])


if __name__ == "__main__":
    unittest.main()
