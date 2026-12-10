#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_forward_plan.py
# Description: The plan ahead (5.152.0): every half hour decided by the planner the
#              supervisor acts on, the energy carried as that planner carries it,
#              the words a person reads, and how the plugin publishes it.
# Author:      CliveS & Claude Fable 5.2
# Date:        10-12-2026 16:30
# Version:     1.0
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
        inputs = _inputs((16, 0), 95.0)
        calls = []
        real = fs.plan

        def spy(i):
            decision = real(i)
            calls.append((i.now, i.sale_paused_at, decision.sale_tail))
            return decision
        with patch.object(fp.fs, "plan", side_effect=spy):
            fp.build(inputs, 4)
        tails = [n for n, (_now, _paused, tail) in enumerate(calls) if tail]
        self.assertTrue(tails, "the fixture must reach the end of a sale")
        first = tails[0]
        self.assertIsNone(calls[first][1])
        self.assertEqual(calls[first + 1][1], calls[first][0])
        for _now, paused, _tail in calls[first + 1:]:
            self.assertIsNotNone(paused)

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
        inputs = _inputs((16, 0), 95.0)
        first = fs.plan(inputs)
        self.assertEqual(first.mode, fs.MODE_EXPORT)
        plan = fp.build(inputs, 3)
        selling = [s for s in plan.slots if s.action == fp.ACTION_SELL]
        self.assertGreater(sum(s.export_kwh for s in selling), 5.0)
        self.assertGreaterEqual(min(s.soc_end_pct for s in plan.slots),
                                first.household_floor_pct - 0.1)
        for s in selling:                                    # nothing charges in a sale
            self.assertLessEqual(s.battery_kwh, 0.0)

    def test_a_promised_export_is_sold_in_its_own_slot(self):
        event = FS._axle(DAY, 20, 21, kw=3.0)
        plan = fp.build(_inputs((19, 30), 80.0, commitments=(event,)), 3)
        in_event = [s for s in plan.slots
                    if s.start >= event.start and s.end <= event.end]
        self.assertAlmostEqual(sum(s.export_kwh for s in in_event), 3.0, delta=0.05)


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
                               "to the grid at the peak price. Lowest 20% at about "
                               "2am tomorrow.")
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
            "houseKwh", "importKwh", "exportKwh", "batteryKwh"})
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
        self.assertIsNone(fp.summary(fp.build(None)))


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
        self.assertEqual(self.dev.states["planBatteryLowestPct"], 20)
        self.assertEqual(self.dev.states["planBatteryFullAt"], "not in this plan")
        self.assertTrue(self.dev.states["planSummary"].startswith("Running the house"))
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
        self.assertIn("standing aside: an Axle event is running.", said[-1])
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
        self.assertIn('with stage("plan ahead", now, "last_forward_plan", FORWARD_PLAN_INTERVAL):', src)
        self.assertEqual(plugin.FORWARD_PLAN_INTERVAL, 300)


if __name__ == "__main__":
    unittest.main()
