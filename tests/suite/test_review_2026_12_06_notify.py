#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_review_2026_12_06_notify.py
# Description: Pins the notification, event and menu fixes from the 06-12-2026 deep
#              review: every Pushover made ASCII, capped at a sentence end and
#              answered with whether it went (22), the power-cut and storm alerts
#              in plain English (27, 40, 41), the Axle shortfall heads-up (47), a
#              Saving Session marked as announced only when its message went (76),
#              a message that can be written only once kept and tried again (77),
#              the hand-back actions reading the inverter's answer (78), a full
#              session not remembered as refused (79), the remembered-id lists
#              kept in order (80), a preference changed at run time written to
#              disk at once (81, 88, 90), exportStopped fired on every path that
#              stops an export (87) and a manual force action that fails saying
#              so and letting Flux back in (127).
#
#              Nothing here sends anything: Pushover and Email+ are stand-ins.
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.0

import json
import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))

import test_device_lifecycle as DL         # noqa: E402  (its indigo stand-ins)
import test_flux_supervisor as FS          # noqa: E402  (its supervisor harness)
import test_plugin as tp                   # noqa: E402  (the stubs the older tests use)
import test_free_hour_plugin as FH         # noqa: E402  (the free-hour ledger harness)
import test_happy_hour_plugin as HH        # noqa: E402  (the Happy Hour booking harness)
import test_met_office_second_source as MO  # noqa: E402  (a feed shaped like the live one)
import test_cheap_window_minimum as CW     # noqa: E402  (the cheap-window charge harness)
import test_review_2026_11_01 as R11       # noqa: E402  (a plugin with a data folder)
import test_review_2026_12_06_tick as TK   # noqa: E402  (the real-plugin and tick harnesses)
import plugin                              # noqa: E402
import storm_watch                         # noqa: E402
import unsent_pushes                       # noqa: E402
import flux_strategy as fs                 # noqa: E402
import free_hour_credits                   # noqa: E402

UTC    = timezone.utc
LONDON = ZoneInfo("Europe/London")
POUND  = "\u00a3"
NOW    = 1_800_000_000.0


def _is_plain(case, text, sentence=True):
    """What every message written for a person must be: ASCII apart from the
    pound sign, no pipes, no equals signs and, for a body, a full stop."""
    case.assertEqual([ch for ch in text if ord(ch) > 127 and ch != POUND], [], text)
    case.assertNotIn("|", text)
    case.assertNotIn("=", text)
    if sentence:
        case.assertTrue(text.rstrip().endswith("."), text)


def _lines(logged, needle, level=None):
    """The log() calls that hold `needle` (and, if given, were made at `level`)."""
    return [c.args[0] for c in logged.call_args_list
            if needle in str(c.args[0])
            and (level is None or c.kwargs.get("level") == level)]


# ================================================================
# Finding 22 - every Pushover: ASCII, capped at a sentence end, and an answer
# ================================================================

class _Push:
    """Runs the real _send_pushover against a stand-in Pushover plugin."""

    def __init__(self, quiet=False, user="user-key", enabled=True, present=True, raises=None):
        self.p = plugin.Plugin.__new__(plugin.Plugin)
        self.p.pluginPrefs = {}
        self.p._resolve_pushover_user = lambda: user
        self.p._is_in_quiet_hours     = lambda: quiet
        self.pushover = MagicMock(name="Pushover plugin")
        self.pushover.isEnabled.return_value = enabled
        if raises is not None:
            self.pushover.executeAction.side_effect = raises
        self.present = present
        self.logged  = None

    def send(self, title, body, priority="0"):
        with DL._indigo_with() as stub, patch.object(plugin, "log") as logged:
            stub.server.getPlugin.return_value = self.pushover if self.present else None
            result = self.p._send_pushover(title, body, priority=priority)
        self.logged = logged
        return result

    @property
    def props(self):
        return self.pushover.executeAction.call_args.kwargs["props"]


LONG_BODY = " ".join(f"Sentence number {n} says something about the battery."
                     for n in range(60))


class TestSendPushoverSaysWhetherItWent(unittest.TestCase):

    def test_a_message_handed_to_pushover_is_true(self):
        push = _Push()
        self.assertIs(push.send("The mains power is back", "It came back at 2pm."), True)
        self.assertEqual(push.props["msgTitle"], "The mains power is back")
        self.assertEqual(push.props["msgBody"], "It came back at 2pm.")
        self.assertEqual(push.props["msgUser"], "user-key")

    def test_a_message_that_did_not_go_is_false(self):
        for why, push in (("no user key", _Push(user="")),
                          ("quiet hours", _Push(quiet=True)),
                          ("Pushover switched off", _Push(enabled=False)),
                          ("Pushover not installed", _Push(present=False)),
                          ("an error", _Push(raises=RuntimeError("boom")))):
            with self.subTest(why=why):
                self.assertIs(push.send("Title", "Body."), False)
                if why != "an error":
                    push.pushover.executeAction.assert_not_called()

    def test_a_high_priority_message_goes_in_quiet_hours(self):
        push = _Push(quiet=True)
        self.assertIs(push.send("Amber wind warning", "Body.", priority="1"), True)
        self.assertEqual(push.props["msgPriority"], "1")

    def test_a_pushover_plugin_that_is_off_is_an_error_naming_the_message(self):
        push = _Push(enabled=False)
        push.send("Amber wind warning", "Body.", priority="1")
        errors = _lines(push.logged, "Amber wind warning", level="ERROR")
        self.assertEqual(len(errors), 1)
        self.assertIn("not sent", errors[0])
        _is_plain(self, errors[0])


class TestSendPushoverFitsTheCap(unittest.TestCase):

    def test_a_long_body_is_cut_at_the_end_of_a_sentence_and_says_so(self):
        self.assertGreater(len(LONG_BODY), plugin.PUSHOVER_BODY_CAP)
        push = _Push()
        self.assertIs(push.send("A long one", LONG_BODY), True)
        body = push.props["msgBody"]
        self.assertLessEqual(len(body), plugin.PUSHOVER_BODY_CAP)
        self.assertTrue(body.endswith(plugin.PUSHOVER_CUT_CLOSING))
        head = body[:-len(plugin.PUSHOVER_CUT_CLOSING)].rstrip()
        self.assertTrue(head.endswith("."), head[-40:])
        # What was kept is the start of the message, whole sentences only.
        self.assertTrue(LONG_BODY.startswith(head))
        self.assertEqual(LONG_BODY[len(head)], " ")
        # As much as fits: one more sentence would not have.
        following = LONG_BODY[len(head) + 1:].split(". ")[0] + "."
        self.assertGreater(len(head) + 1 + len(following) + 1
                           + len(plugin.PUSHOVER_CUT_CLOSING), plugin.PUSHOVER_BODY_CAP)

    def test_the_whole_text_of_a_cut_message_is_in_the_log(self):
        push = _Push()
        push.send("A long one", LONG_BODY)
        whole = _lines(push.logged, "Sentence number 59")
        self.assertEqual(len(whole), 1)
        self.assertIn("A long one", whole[0])
        self.assertIn("cut short", whole[0])

    def test_a_body_that_fits_is_sent_as_it_is(self):
        for body in ("Short.", "x" * plugin.PUSHOVER_BODY_CAP):
            with self.subTest(length=len(body)):
                push = _Push()
                push.send("Title", body)
                self.assertEqual(push.props["msgBody"], body)
                self.assertEqual(_lines(push.logged, "cut short"), [])

    def test_the_cap_helper(self):
        cap = plugin._cap_pushover_body
        self.assertEqual(cap("Fits."), ("Fits.", False))
        self.assertEqual(cap(None), ("", False))
        self.assertEqual(cap("x" * 1024), ("x" * 1024, False))
        body, cut = cap("x" * 1025)                     # nothing to cut at
        self.assertTrue(cut)
        self.assertLessEqual(len(body), 1024)
        self.assertTrue(body.endswith(plugin.PUSHOVER_CUT_CLOSING))
        body, cut = cap("word " * 400)                  # no sentence: a whole word
        self.assertTrue(cut)
        self.assertLessEqual(len(body), 1024)
        self.assertTrue(body.endswith("word " + plugin.PUSHOVER_CUT_CLOSING))
        body, cut = cap("One line.\n" * 200)            # lines count as sentence ends
        self.assertTrue(cut)
        self.assertLessEqual(len(body), 1024)
        self.assertTrue(body.endswith("One line. " + plugin.PUSHOVER_CUT_CLOSING))
        body, cut = cap("First. Second. Third. Fourth. Fifth. Sixth. Seventh.", cap=40)
        self.assertEqual((body, cut), ("First. " + plugin.PUSHOVER_CUT_CLOSING, True))


class TestSendPushoverIsAscii(unittest.TestCase):

    def test_title_and_body_reach_pushover_as_ascii_with_the_pound_sign_kept(self):
        push = _Push()
        push.send("Storm \u2014 amber", f"It\u2019s 12\u00b0 outside \u2026 about {POUND}2.61 "
                                        f"\u2013 so \u201cfine\u201d \u2192 carry on.")
        title, body = push.props["msgTitle"], push.props["msgBody"]
        self.assertEqual(title, "Storm, amber")
        for text in (title, body):
            _is_plain(self, text, sentence=False)
        self.assertIn("It's 12 degrees outside", body)
        self.assertIn(f"{POUND}2.61", body)
        self.assertIn('"fine"', body)

    def test_a_dash_becomes_words_and_leaves_no_stray_space(self):
        plain = plugin._ascii_plain
        self.assertEqual(plain("lost \u2014 on battery"), "lost, on battery")
        self.assertEqual(plain("lost\u2014on battery"), "lost, on battery")
        self.assertEqual(plain("5pm \u2013 7pm"), "5pm to 7pm")
        self.assertEqual(plain("5\u20137"), "5 to 7")


# ================================================================
# Findings 27 and 41 - the power-cut alerts
# ================================================================

CUT_AT = datetime(2026, 12, 6, 14, 5, tzinfo=LONDON)


class TestPowerCutAlertText(unittest.TestCase):

    def test_the_cut_says_what_happened_in_the_title_and_when_in_words(self):
        title, head = plugin._power_cut_alert_text("lost", CUT_AT, "Off-grid (auto)")
        self.assertEqual(title, "Power cut: the house is running on the battery")
        self.assertEqual(head, "The mains power went off at 2:05pm. The house is now running "
                               "on the Sigenergy battery, and the inverter switched over by "
                               "itself.")
        _is_plain(self, title, sentence=False)
        _is_plain(self, head)
        self.assertNotIn("Off-grid", head)
        self.assertNotIn("2026", head)                  # no date-and-seconds stamp

    def test_the_inverters_other_modes_are_said_in_words_or_quoted(self):
        text = plugin._power_cut_alert_text
        self.assertIn("switched over by hand", text("lost", CUT_AT, "Off-grid (manual)")[1])
        self.assertIn('the inverter reports "Off-grid (island)"',
                      text("lost", CUT_AT, "Off-grid (island)")[1])
        self.assertEqual(text("lost", CUT_AT, "")[1],
                         "The mains power went off at 2:05pm. The house is now running "
                         "on the Sigenergy battery.")

    def test_the_restore_gives_the_length_of_the_cut_in_words(self):
        for seconds, said in ((1, "1 second"), (83, "83 seconds"), (119, "119 seconds"),
                              (240, "4 minutes"), (3600, "1 hour"),
                              (4800, "1 hour and 20 minutes"),
                              (7260, "2 hours and 1 minute"), (9000, "2 hours and 30 minutes")):
            with self.subTest(seconds=seconds):
                title, head = plugin._power_cut_alert_text(
                    "restored", CUT_AT, outage_seconds=seconds)
                self.assertEqual(title, "The mains power is back")
                self.assertEqual(head, f"The mains power came back at 2:05pm, after a cut "
                                       f"of {said}.")
                _is_plain(self, head)

    def test_a_cut_of_unknown_length_gives_no_length(self):
        for unknown in (None, "", "soon", float("nan"), -5):
            with self.subTest(unknown=unknown):
                _title, head = plugin._power_cut_alert_text(
                    "restored", CUT_AT, outage_seconds=unknown)
                self.assertEqual(head, "The mains power came back at 2:05pm.")

    def test_the_time_is_local_in_summer_too(self):
        summer = datetime(2026, 7, 4, 13, 5, tzinfo=UTC).astimezone(LONDON)   # 14:05 BST
        self.assertIn("at 2:05pm", plugin._power_cut_alert_text("lost", summer, "")[1])


class _CutStub:
    """The least _send_power_cut_notification needs, with both channels caught."""

    def __init__(self, lines=("The battery is at 74%, which is 25.9 kWh stored.",)):
        self.pluginPrefs = {"powerCutNotify": True}
        self.lines       = list(lines)
        self.sent        = []

    def _send_pushover(self, title, body, priority="0"):
        self.sent.append((title, body, priority))
        return True

    def _power_cut_status_lines(self, kind):
        return list(self.lines)

    def _resolve_powercut_email(self):
        return "someone@example.com"


class TestPowerCutNotification(unittest.TestCase):

    def _send(self, kind, **kw):
        stub = _CutStub()
        with DL._indigo_with() as ind, patch.object(plugin, "log"), \
                patch.object(plugin, "_london_now", return_value=CUT_AT):
            plugin.Plugin._send_power_cut_notification(stub, kind, **kw)
        return stub, ind.server.sendEmailTo

    def test_the_restore_message_on_both_channels(self):
        stub, email = self._send("restored", detail=" (duration 83s)", outage_seconds=83.4)
        title, body, priority = stub.sent[0]
        self.assertEqual(title, "The mains power is back")
        self.assertEqual(priority, "0")
        self.assertEqual(body, "The mains power came back at 2:05pm, after a cut of 83 seconds."
                               "\n\nThe battery is at 74%, which is 25.9 kWh stored.")
        self.assertNotIn("duration", body)
        email.assert_called_once()
        self.assertEqual(email.call_args.args[0], "someone@example.com")
        self.assertEqual(email.call_args.kwargs["subject"], title)
        self.assertEqual(email.call_args.kwargs["body"], body)
        for paragraph in body.split("\n\n"):
            _is_plain(self, paragraph)

    def test_the_cut_message_on_both_channels(self):
        stub, email = self._send("lost", detail="Off-grid (auto)")
        title, body, _priority = stub.sent[0]
        self.assertEqual(title, "Power cut: the house is running on the battery")
        self.assertTrue(body.startswith("The mains power went off at 2:05pm."))
        self.assertEqual(email.call_args.kwargs["subject"], title)
        _is_plain(self, title, sentence=False)

    def test_a_restore_with_no_recorded_start_still_sends(self):
        stub, _email = self._send("restored", detail="")
        self.assertTrue(stub.sent[0][1].startswith("The mains power came back at 2:05pm.\n\n"))

    def test_the_battery_paragraph_is_whole_sentences(self):
        case = tp.TestPowerCutStatusLines("test_lost_reports_battery_load_and_runtime")
        for kind, tail in (("lost", r"That is enough to carry it for about .+ at that load\."),
                           ("restored", r"That would give about .+ of backup at that load "
                                        r"if the power goes again\.")):
            with self.subTest(kind=kind):
                line = case._lines(kind, data={"batterySoc": 74.0,
                                               "homePowerWatts": 647.0})[0]
                self.assertRegex(line, r"^The battery is at 74%, which is 25\.9 kWh stored, "
                                       r"and the house is drawing 647 W\. " + tail + "$")
                _is_plain(self, line)

    def test_a_battery_reading_with_no_load_is_still_a_sentence(self):
        case = tp.TestPowerCutStatusLines("test_lost_reports_battery_load_and_runtime")
        line = case._lines("lost", data={"batterySoc": 74.0})[0]
        self.assertEqual(line, "The battery is at 74%, which is 25.9 kWh stored.")


class _ReachedTheEnergyCounters(Exception):
    """Raised by the stand-in for the step after the power-cut block, so the
    test stops there and needs none of the accounting that follows it."""


class TestTheRestoreAlertIsGivenTheLengthOfTheCut(unittest.TestCase):

    def _poll(self, grid_status, started_ago_s=None, export_enabled=False, **prefs):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {"exportEnabled": export_enabled, **prefs}
        p.store = {"modbus_consecutive_failures": 0, "power_cut_events": [],
                   "power_cut_started_at": None, "grid_status_prev": "On-grid"}
        if started_ago_s is not None:
            p.store["power_cut_started_at"] = (datetime.now(UTC)
                                               - timedelta(seconds=started_ago_s))
        for name in ("_house_cost_step", "_save_accumulators", "_trigger_event",
                     "_send_power_cut_notification"):
            setattr(p, name, MagicMock(name=name))
        p._solar_refill_outlook        = MagicMock(return_value=None)
        p._power_cut_lockout_soc_floor = lambda: 50.0
        p._observe_energy_counters     = MagicMock(side_effect=_ReachedTheEnergyCounters)
        with patch.object(plugin, "log") as log, self.assertRaises(_ReachedTheEnergyCounters):
            p._apply_modbus_result({"gridStatus": grid_status, "batterySoc": 60.0})
        p.logged = [call.args[0] for call in log.call_args_list]
        return p

    def test_the_log_says_on_flux_that_the_sale_waits_for_all_four_hours(self):
        """5.154.3: the line named only the two early releases, and neither lets the sale go."""
        for prefs, told in (({"fluxEnabled": True, "fluxCommissioned": True}, True), ({}, False)):
            p = self._poll("On-grid", started_ago_s=67, export_enabled=True, **prefs)
            line, = [said for said in p.logged if "Grid restored" in said]
            self.assertTrue(line.endswith("on its own; the Flux sale waits for all of it)" if told
                                          else "refill that reserve on its own)"), line)

    def test_the_length_is_passed_as_a_number_of_seconds(self):
        for export_enabled in (False, True):
            with self.subTest(export_enabled=export_enabled):
                p = self._poll("On-grid", started_ago_s=83, export_enabled=export_enabled)
                p._send_power_cut_notification.assert_called_once()
                call = p._send_power_cut_notification.call_args
                self.assertEqual(call.args[:1], ("restored",))
                self.assertGreaterEqual(call.kwargs["outage_seconds"], 83.0)
                self.assertLess(call.kwargs["outage_seconds"], 88.0)
                self.assertIsNone(p.store["power_cut_started_at"])

    def test_the_cut_itself_still_names_the_inverters_mode(self):
        p = self._poll("Off-grid (auto)")
        p._send_power_cut_notification.assert_called_once_with("lost", detail="Off-grid (auto)")

    def test_an_unmapped_reading_is_neither_a_cut_nor_a_restore(self):
        for started in (None, 83):
            with self.subTest(in_a_cut=started is not None):
                p = self._poll("Unknown (7)", started_ago_s=started)
                p._send_power_cut_notification.assert_not_called()
                self.assertEqual(p.store["power_cut_started_at"] is None, started is None)


# ================================================================
# Findings 40 and 41 - the storm alerts
# ================================================================

def _warning(level="yellow", hazards=("wind",), start=None, source="Met Office"):
    return {"source": source, "level": level, "hazards": list(hazards), "start": start}


def _reason(*warnings):
    """A reason as the feeds give it: their own text, and the same warnings as records."""
    return storm_watch.StormReason(
        "MeteoAlarm YELLOW onset Sat 05 Dec 20:00 UTC: Wind | Met Office YELLOW wind", warnings)


WINTER_NOON = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
SUMMER_NOON = datetime(2026, 7, 4, 11, 0, tzinfo=UTC)
RESERVE_SENTENCE = ("The battery is being kept at 50% or more in case of a power cut, with "
                    "nothing bought from the grid above that, and export waits until the "
                    "battery is nearly full.")


class TestStormAlertText(unittest.TestCase):

    def _text(self, level, reason, now=WINTER_NOON, place="York"):
        title, body = plugin._storm_alert_text(level, reason, place, now, 50.0)
        _is_plain(self, title, sentence=False)
        _is_plain(self, body)
        self.assertNotIn("UTC", body)
        self.assertNotIn("MeteoAlarm", body)            # the feed's own text is never quoted
        return title, body

    def test_a_yellow_warning_says_the_hazard_and_the_local_start(self):
        start = datetime(2026, 12, 5, 20, 0, tzinfo=UTC)
        title, body = self._text("yellow", _reason(_warning(start=start)))
        self.assertEqual(title, "Yellow wind warning: battery kept at 50% or more")
        self.assertEqual(body, "There is a yellow warning for wind in York, starting at 8pm "
                               "tonight. " + RESERVE_SENTENCE)

    def test_the_start_is_local_time_in_summer(self):
        start = datetime(2026, 7, 4, 19, 0, tzinfo=UTC)          # 8pm BST
        _title, body = self._text("yellow", _reason(_warning(start=start)), now=SUMMER_NOON)
        self.assertIn("starting at 8pm tonight.", body)

    def test_tomorrow_and_already_started_are_said_as_such(self):
        tomorrow = datetime(2026, 12, 6, 3, 0, tzinfo=UTC)
        self.assertIn(", starting at 3am tomorrow.",
                      self._text("yellow", _reason(_warning(start=tomorrow)))[1])
        earlier = datetime(2026, 12, 5, 6, 0, tzinfo=UTC)
        self.assertIn(", in force since 6am today.",
                      self._text("yellow", _reason(_warning(start=earlier)))[1])

    def test_one_two_and_three_hazards(self):
        for hazards, said in ((("snow",), "snow"), (("snow", "ice"), "snow and ice"),
                              (("wind", "rain", "flooding"), "wind, rain and flooding")):
            with self.subTest(hazards=hazards):
                title, body = self._text("yellow", _reason(_warning(hazards=hazards)))
                self.assertIn(f"a yellow warning for {said} in York.", body)
                self.assertTrue(title.startswith(f"Yellow {said} warning:"))

    def test_amber_and_red_say_what_they_mean_for_the_power(self):
        title, body = self._text("amber", _reason(_warning(level="amber")))
        self.assertEqual(title, "Amber wind warning: battery kept at 50% or more")
        self.assertIn("There is an amber warning for wind in York. Power cuts are possible. ",
                      body)
        title, body = self._text("red", _reason(_warning(level="red")))
        self.assertEqual(title, "RED wind warning: power cuts are likely")
        self.assertIn("There is a red warning for wind in York. Power cuts are likely. ", body)

    def test_only_the_warnings_at_the_level_alerted_are_described(self):
        reason = _reason(
            _warning(level="yellow", hazards=("rain",),
                     start=datetime(2026, 12, 5, 13, 0, tzinfo=UTC)),
            _warning(level="amber", hazards=("wind",),
                     start=datetime(2026, 12, 5, 21, 0, tzinfo=UTC)))
        _title, body = self._text("amber", reason)
        self.assertIn("an amber warning for wind in York, starting at 9pm tonight.", body)
        self.assertNotIn("rain", body)

    def test_a_reason_with_no_records_says_less_and_quotes_nothing(self):
        title, body = self._text("yellow", "MeteoAlarm YELLOW onset Sat 05 Dec 20:00 UTC: Wind")
        self.assertEqual(title, "Yellow weather warning: battery kept at 50% or more")
        self.assertEqual(body, "There is a yellow weather warning in York. " + RESERVE_SENTENCE)

    def test_a_warning_with_no_start_time_gives_none(self):
        _title, body = self._text("yellow", _reason(_warning(start=None)))
        self.assertIn("a yellow warning for wind in York. The battery", body)

    def test_the_met_office_feed_gives_the_records(self):
        level, reason = storm_watch.check_met_office_level(
            "North East England", MO._NOW, xml_bytes=MO._RSS)
        self.assertEqual(level, "amber")
        self.assertIsInstance(reason, str)
        self.assertIn("AMBER wind", reason)              # the text is what it was
        self.assertEqual([(w["source"], w["level"], w["hazards"]) for w in reason.warnings],
                         [("Met Office", "amber", ["wind"]), ("Met Office", "yellow", ["wind"])])
        self.assertEqual(reason.warnings[0]["start"], datetime(2026, 10, 24, 20, 0, tzinfo=UTC))
        # The higher of the two sources is passed through with its records.
        _level, combined = plugin._combine_storm_sources(("yellow", "MeteoAlarm text"),
                                                         (level, reason))
        title, body = self._text("amber", combined, now=MO._NOW)
        self.assertEqual(title, "Amber wind warning: battery kept at 50% or more")
        self.assertIn("starting at 9pm tonight.", body)   # 20:00 UTC is 9pm BST


class _StormStub(tp.TestApplyStormResultLocName._Stub):
    """The older storm stub, with a Pushover that can fail to go."""

    def __init__(self, store, prefs=None, answers=()):
        super().__init__(store, prefs if prefs is not None else {"siteLocationName": "York"})
        self.answers = list(answers)
        self.saved   = 0

    def _send_pushover(self, title, body, priority="0"):
        self.sent.append((title, body, priority))
        return self.answers.pop(0) if self.answers else True

    def _save_accumulators(self):
        self.saved += 1


class TestTheStormMarkMovesOnlyWhenTheMessageWent(unittest.TestCase):

    def _apply(self, stub, level, reason="feed text"):
        with patch.object(plugin, "log"):
            plugin.Plugin._apply_storm_result(stub, level, reason)

    def test_a_yellow_that_could_not_be_sent_is_tried_again_next_poll(self):
        stub = _StormStub({"storm_level": "none", "storm_alerted_level": "none"},
                          answers=[False, False, True])
        self._apply(stub, "yellow")
        self.assertEqual(stub.store["storm_level"], "yellow")     # the reserve is on anyway
        self.assertEqual(stub.store["storm_alerted_level"], "none")
        self.assertEqual(stub.saved, 0)
        self._apply(stub, "yellow")
        self.assertEqual(stub.store["storm_alerted_level"], "none")
        self._apply(stub, "yellow")
        self.assertEqual(len(stub.sent), 3)
        self.assertEqual(stub.store["storm_alerted_level"], "yellow")
        self.assertEqual(stub.saved, 1)
        self._apply(stub, "yellow")                               # told: no fourth message
        self.assertEqual(len(stub.sent), 3)

    def test_an_all_clear_that_could_not_be_sent_is_tried_again(self):
        stub = _StormStub({"storm_level": "amber", "storm_alerted_level": "amber"},
                          answers=[False, True])
        self._apply(stub, "none")
        self.assertEqual(stub.store["storm_level"], "none")
        self.assertEqual(stub.store["storm_alerted_level"], "amber")
        self._apply(stub, "none")
        self.assertEqual(len(stub.sent), 2)
        self.assertEqual(stub.store["storm_alerted_level"], "none")
        self._apply(stub, "none")
        self.assertEqual(len(stub.sent), 2)

    def test_a_feed_lost_message_that_could_not_be_sent_leaves_the_all_clear_owed(self):
        stub = _StormStub({"storm_level": "amber", "storm_alerted_level": "amber",
                           "storm_poll_failures": plugin.STORM_POLL_FAIL_LIMIT - 1},
                          answers=[False, True])
        self._apply(stub, None, "feed unreachable")
        self.assertEqual(stub.store["storm_level"], "none")       # the reserve is released
        self.assertEqual(stub.store["storm_alerted_level"], "amber")
        self._apply(stub, "none")                                 # the feed is back
        self.assertEqual(stub.store["storm_alerted_level"], "none")
        self.assertIn("cleared", stub.sent[-1][0])

    def test_a_new_warning_after_an_all_clear_that_never_went_is_still_told(self):
        """The mark still says amber because its all-clear did not go. A yellow
        that starts next must not be judged already told."""
        stub = _StormStub({"storm_level": "none", "storm_alerted_level": "amber"})
        self._apply(stub, "yellow")
        self.assertEqual(len(stub.sent), 1)
        self.assertTrue(stub.sent[0][0].startswith("Yellow"))
        self.assertEqual(stub.store["storm_alerted_level"], "yellow")

    def test_and_if_that_one_cannot_be_sent_either_it_is_tried_again(self):
        stub = _StormStub({"storm_level": "none", "storm_alerted_level": "amber"},
                          answers=[False, True])
        self._apply(stub, "yellow")
        self.assertEqual(stub.store["storm_alerted_level"], "none")
        self._apply(stub, "yellow")
        self.assertEqual(len(stub.sent), 2)
        self.assertEqual(stub.store["storm_alerted_level"], "yellow")

    def test_a_drop_from_amber_to_yellow_in_one_storm_is_still_not_an_alert(self):
        stub = _StormStub({"storm_level": "amber", "storm_alerted_level": "amber"})
        self._apply(stub, "yellow")
        self.assertEqual(stub.sent, [])
        self.assertEqual(stub.store["storm_alerted_level"], "amber")

    def test_the_messages_are_plain_and_carry_no_feed_text(self):
        stub = _StormStub({"storm_level": "none", "storm_alerted_level": "none"})
        self._apply(stub, "yellow", _reason(_warning(
            start=datetime.now(UTC) + timedelta(hours=3))))
        self._apply(stub, "none", "no warnings")
        self.assertEqual([t for t, _b, _p in stub.sent][1], "The weather warning has cleared")
        for title, body, _priority in stub.sent:
            _is_plain(self, title, sentence=False)
            _is_plain(self, body)
            self.assertNotIn("MeteoAlarm", body)
        self.assertEqual(stub.sent[1][1], "The weather warning for York has ended. The "
                                          "battery and export are back to their normal running.")

    def test_the_feed_lost_message_is_plain(self):
        stub = _StormStub({"storm_level": "yellow", "storm_alerted_level": "yellow",
                           "storm_poll_failures": plugin.STORM_POLL_FAIL_LIMIT - 1})
        self._apply(stub, None, "feed unreachable")
        title, body, priority = stub.sent[0]
        self.assertEqual(title, "Storm feed lost: the battery reserve is released")
        self.assertIn("the battery reserve kept for the yellow warning has been released", body)
        self.assertEqual(priority, "0")
        _is_plain(self, body)
        self.assertEqual(stub.store["storm_alerted_level"], "none")


# ================================================================
# Finding 47 - the Axle shortfall heads-up
# ================================================================

class TestVppShortfallAlertText(unittest.TestCase):

    def _text(self, start=None, hours=1, now=None, daytime=False, flux=False):
        event = None
        if start is not None:
            event = {"start_time": start, "end_time": start + timedelta(hours=hours)}
        title, body = plugin._vpp_shortfall_alert_text(
            event, 40.0, 14.0, 18.2, 4.2, daytime, flux,
            now or datetime(2026, 12, 6, 12, 0, tzinfo=UTC))
        _is_plain(self, title, sentence=False)
        for paragraph in body.split("\n\n"):
            _is_plain(self, paragraph)
        self.assertNotIn("SOC", body)
        return title, body

    def test_the_title_names_the_window_and_the_body_says_what_each_figure_is(self):
        title, body = self._text(start=datetime(2026, 12, 6, 19, 0, tzinfo=LONDON))
        self.assertEqual(title, "The battery is short for the 7pm Axle window")
        self.assertEqual(body.split("\n\n")[0],
                         "The Axle window from 7pm to 8pm tonight needs 18.2 kWh in the "
                         "battery and it holds 14 kWh, which is 40% full, so it is short "
                         "by 4.2 kWh.")
        self.assertIn("The window still goes ahead.", body)
        self.assertIn("Nothing is bought from the grid to make up the difference.", body)

    def test_the_window_is_local_time_in_summer(self):
        title, body = self._text(start=datetime(2026, 7, 4, 18, 0, tzinfo=UTC),
                                 now=datetime(2026, 7, 4, 11, 0, tzinfo=UTC))
        self.assertEqual(title, "The battery is short for the 7pm Axle window")
        self.assertIn("The Axle window from 7pm to 8pm tonight needs", body)

    def test_a_window_tomorrow_is_said_as_tomorrow(self):
        _title, body = self._text(start=datetime(2026, 12, 7, 16, 30, tzinfo=LONDON), hours=2)
        self.assertIn("The Axle window from 4:30pm to 6:30pm tomorrow needs", body)

    def test_each_floor_is_said_in_words(self):
        self.assertIn("down to its health floor, and the sun refills it afterwards.",
                      self._text(daytime=True)[1])
        self.assertIn("down to the dawn reserve, which is kept back to last the night.",
                      self._text(daytime=False)[1])
        self.assertIn("down to what is set aside for the Flux reserve and for later events.",
                      self._text(daytime=True, flux=True)[1])

    def test_an_event_with_no_times_is_the_next_window(self):
        for event_start in (None, datetime(2026, 12, 6, 19, 0)):       # none, and a naive one
            with self.subTest(start=event_start):
                title, body = self._text(start=event_start)
                self.assertEqual(title, "The battery is short for the next Axle window")
                self.assertTrue(body.startswith("The next Axle window needs 18.2 kWh"))

    def test_the_pre_charge_sends_it(self):
        case = tp.TestVppShortfallAlert("test_shortfall_alerts")
        p = case._p(soc_pct=5.0)
        p._flux_armed = lambda: False
        with patch.object(plugin, "vpp_log"), patch.object(plugin, "log"):
            p._start_vpp_precharge(case._event())
        title, body = p._send_pushover.call_args.args[:2]
        self.assertRegex(title, r"^The battery is short for the (\d{1,2}(:\d\d)?[ap]m|midday|midnight) Axle window$")
        _is_plain(self, title, sentence=False)
        for paragraph in body.split("\n\n"):
            _is_plain(self, paragraph)
        self.assertNotIn("SOC", body)
        self.assertEqual(p._send_pushover.call_args.kwargs.get("priority"), "0")


# ================================================================
# Findings 76 and 79 - a Saving Session is marked as told only when it was
# ================================================================

class _SessionStub(tp.TestCheckSavingSessions._Stub):
    """The older Saving Sessions stub, with a Pushover that can fail to go."""

    def __init__(self, data, answers=(), **kw):
        super().__init__(data, **kw)
        self.answers = list(answers)

    def _send_pushover(self, title, body, priority="0"):
        self.sent.append((title, body, priority))
        return self.answers.pop(0) if self.answers else True


def _session(capacity=None, joined=False, answers=(), prefs=None, store=None):
    """One Saving Session tomorrow at 6pm, and the stub that is told about it."""
    T = tp.TestCheckSavingSessions
    start = (datetime.now(UTC) + timedelta(days=1)).astimezone(LONDON).replace(
        hour=18, minute=0, second=0, microsecond=0).astimezone(UTC)
    event = T._event(T, "7", start, start + timedelta(hours=1), points=68)
    event["capacity"] = capacity
    event["joined"]   = joined
    stub = _SessionStub({"has_joined": True, "token_balance": 1, "events": [event]},
                        answers=answers, prefs=prefs, store=store)
    stub._saving_session_for_us = lambda e: True
    stub._session_join_verdict  = lambda *args: (True, "")
    return stub, event


def _poll(stub):
    with patch.object(plugin, "log") as logged:
        plugin.Plugin._check_saving_sessions(stub)
    return logged


class TestASessionIsMarkedOnlyWhenItsMessageWent(unittest.TestCase):

    def test_an_announcement_that_did_not_go_is_sent_on_a_later_poll(self):
        stub, _event = _session(answers=[False, False, True])
        logs = [_poll(stub)]
        self.assertNotIn("7", stub.store["saving_sessions_notified"])
        self.assertEqual(stub.saved, 0)
        logs.append(_poll(stub))
        self.assertNotIn("7", stub.store["saving_sessions_notified"])
        logs.append(_poll(stub))
        self.assertEqual(len(stub.sent), 3)                 # tried on each poll
        self.assertIn("7", stub.store["saving_sessions_notified"])
        self.assertEqual(stub.saved, 1)
        logs.append(_poll(stub))
        self.assertEqual(len(stub.sent), 3)                 # and never again
        # The log says it once, not once a poll.
        self.assertEqual(sum(len(_lines(l, "New event E7")) for l in logs), 1)

    def test_the_same_words_are_sent_each_time(self):
        stub, _event = _session(answers=[False, True])
        _poll(stub)
        _poll(stub)
        self.assertEqual(stub.sent[0], stub.sent[1])

    def test_a_message_that_goes_first_time_is_marked_first_time(self):
        stub, _event = _session()
        _poll(stub)
        self.assertEqual(stub.store["saving_sessions_notified"], ["7"])
        self.assertEqual(stub.saved, 1)


class TestAFullSessionIsNotRefusedForGood(unittest.TestCase):

    def test_a_full_session_is_neither_announced_nor_marked_and_is_logged_once(self):
        stub, _event = _session(capacity="FULL")
        logs = [_poll(stub), _poll(stub), _poll(stub)]
        self.assertEqual(stub.sent, [])
        self.assertNotIn("7", stub.store["saving_sessions_notified"])
        said = [line for l in logs for line in _lines(l, "is full")]
        self.assertEqual(len(said), 1)
        self.assertIn("not announced unless places come free", said[0])

    def test_it_is_announced_when_places_come_free_and_it_is_joined(self):
        stub, event = _session(capacity="FULL")
        _poll(stub)
        event["capacity"] = None
        event["joined"]   = True
        _poll(stub)
        self.assertEqual(len(stub.sent), 1)
        self.assertTrue(stub.sent[0][0].endswith("you are in"))
        self.assertIn("7", stub.store["saving_sessions_notified"])

    def test_auto_join_tries_again_once_it_is_no_longer_full(self):
        T = tp.TestAutoJoinSavingSessions
        case = T("test_does_not_attempt_a_full_event")
        event = case._event(capacity="FULL")
        stub = T._Stub(prefs={"savingSessionAutoJoin": True})
        with patch.object(plugin, "log") as logged:
            for _poll_n in range(3):
                stub._auto_join_saving_sessions({"events": [event]}, T.NOW)
            stub.octopus.join_saving_session_event.assert_not_called()
            self.assertEqual(stub.store.get("saving_sessions_join_refused") or [], [])
            self.assertEqual(stub.saved, 0)
            warned = _lines(logged, "E1 is full", level="WARNING")
            self.assertEqual(len(warned), 1)                 # once, not once a poll
            self.assertIn("tried again if places come free", warned[0])
            event["capacity"] = None
            stub._auto_join_saving_sessions({"events": [event]}, T.NOW)
        stub.octopus.join_saving_session_event.assert_called_once()
        self.assertTrue(event["joined"])

    def test_a_real_refusal_is_still_remembered(self):
        T = tp.TestAutoJoinSavingSessions
        case = T("test_does_not_attempt_a_full_event")
        stub = T._Stub(prefs={"savingSessionAutoJoin": True},
                       result={"ok": False, "already": False, "permanent": True,
                               "reason": "not eligible"})
        with patch.object(plugin, "log"):
            stub._auto_join_saving_sessions({"events": [case._event()]}, T.NOW)
        self.assertEqual(stub.store["saving_sessions_join_refused"], ["E1"])
        self.assertEqual(stub.saved, 1)


# ================================================================
# Finding 80 - the remembered ids are kept in order, so the oldest goes first
# ================================================================

class TestRememberedIdsKeepTheirOrder(unittest.TestCase):

    def test_the_helper(self):
        remember = plugin._remember_ids
        self.assertEqual(remember(["a", "b"], ["c"]), ["a", "b", "c"])
        self.assertEqual(remember(["a", "b"], ["b", "a", "c"]), ["a", "b", "c"])
        self.assertEqual(remember(None, [7, "8"]), ["7", "8"])
        self.assertEqual(remember(["a"], None), ["a"])
        self.assertEqual(remember(["a", "b", "c"], ["d"], cap=3), ["b", "c", "d"])
        many = [str(n) for n in range(250)]
        self.assertEqual(remember(many, ["new"]), many[51:] + ["new"])

    def test_the_newest_announcement_is_kept_and_the_oldest_dropped(self):
        old = [str(n) for n in range(1000, 1200)]                # the cap, exactly
        stub, _event = _session(store={"saving_sessions_notified": list(old)})
        _poll(stub)
        self.assertEqual(stub.store["saving_sessions_notified"], old[1:] + ["7"])

    def test_the_newest_refusal_is_kept_and_the_oldest_dropped(self):
        T = tp.TestAutoJoinSavingSessions
        case = T("test_does_not_attempt_a_full_event")
        old = [f"OLD{n}" for n in range(200)]
        stub = T._Stub(prefs={"savingSessionAutoJoin": True},
                       store={"saving_sessions_join_refused": list(old)},
                       result={"ok": False, "already": False, "permanent": True,
                               "reason": "not eligible"})
        with patch.object(plugin, "log"):
            stub._auto_join_saving_sessions({"events": [case._event()]}, T.NOW)
        self.assertEqual(stub.store["saving_sessions_join_refused"], old[1:] + ["E1"])


# ================================================================
# Finding 77 - a message that can be written only once is kept until it goes
# ================================================================

def _entry(key="k", title="Free hour booked", body="I booked your free hour for 1pm.",
           priority="0", at=NOW):
    return {"key": key, "title": title, "body": body, "priority": priority, "at": at}


# Midday in London on Sunday 6 December 2026: far from midnight, so a retry half
# an hour later is on the same day whenever the suite happens to run.
MIDDAY = datetime(2026, 12, 6, 12, 0, tzinfo=LONDON).timestamp()


def _clock_at(when):
    """time.time() pinned to `when` for the plugin (and everything else)."""
    return patch.object(plugin.time, "time", return_value=float(when))


def _a_user_key(key="u-test"):
    """A Pushover user key, whatever IndigoSecrets.py this machine has."""
    return patch.object(plugin, "PUSHOVER_USER_TOKEN", key)


class TestTheUnsentList(unittest.TestCase):

    def test_adding_and_replacing_by_key(self):
        q = unsent_pushes.add([], "a", "Title", "Body.", "0", NOW)
        self.assertEqual(q, [_entry("a", "Title", "Body.")])
        q = unsent_pushes.add(q, "b", "Other", "More.", "1", NOW + 5)
        q = unsent_pushes.add(q, "a", "Title", "Newer words.", "0", NOW + 9)
        self.assertEqual([i["key"] for i in q], ["b", "a"])
        self.assertEqual(q[1]["body"], "Newer words.")
        self.assertEqual(q[1]["at"], NOW)                # it has been waiting since the first
        q = unsent_pushes.add(q, "", "No key", "One.", "0", NOW)
        q = unsent_pushes.add(q, "", "No key", "Two.", "0", NOW)
        self.assertEqual(len(q), 4)                      # a message with no key is never merged

    def test_it_holds_twenty_and_drops_the_oldest(self):
        q = []
        for n in range(25):
            q = unsent_pushes.add(q, f"k{n}", "Title", "Body.", "0", NOW + n)
        self.assertEqual(len(q), unsent_pushes.MAX_KEPT)
        self.assertEqual(q[0]["key"], "k5")
        self.assertEqual(q[-1]["key"], "k24")

    def test_anything_malformed_is_left_out(self):
        good = _entry()
        raw = [good, "text", None, {"title": "No body", "at": NOW},
               {"title": "", "body": "No title.", "at": NOW},
               {"title": "T", "body": "B.", "at": "soon"},
               {"title": "T", "body": "B.", "at": float("nan")},
               {"title": "T", "body": "B."}]
        self.assertEqual(unsent_pushes.clean(raw), [good])
        for not_a_list in (None, "text", {"a": 1}, 5):
            self.assertEqual(unsent_pushes.clean(not_a_list), [])

    def test_a_day_old_message_is_split_off(self):
        fresh, old = _entry("new", at=NOW), _entry("old", at=NOW - unsent_pushes.KEEP_FOR_S)
        live, expired = unsent_pushes.split([old, fresh], NOW)
        self.assertEqual((live, expired), ([fresh], [old]))
        # A time from the future (the clock went back) is tried, not dropped.
        ahead = _entry("ahead", at=NOW + 3600)
        self.assertEqual(unsent_pushes.split([ahead], NOW), ([ahead], []))

    def test_which_messages_go_in_quiet_hours(self):
        self.assertFalse(unsent_pushes.is_high_priority(_entry(priority="0")))
        self.assertTrue(unsent_pushes.is_high_priority(_entry(priority="1")))
        self.assertTrue(unsent_pushes.is_high_priority(_entry(priority="2")))
        self.assertFalse(unsent_pushes.is_high_priority(_entry(priority="high")))


class _Owner:
    """The least _push_or_keep and _retry_unsent_pushes need of a plugin."""

    def __init__(self, answers=(), quiet=False, queue=None):
        self.store   = {"unsent_pushes": list(queue or [])}
        self.answers = list(answers)
        self.quiet   = quiet
        self.sent    = []
        self.saved   = 0

    def _send_pushover(self, title, body, priority="0"):
        self.sent.append((title, body, priority))
        return self.answers.pop(0) if self.answers else True

    def _is_in_quiet_hours(self):
        return self.quiet

    def _save_accumulators(self):
        self.saved += 1

    def _retry_unsent_pushes(self, now):
        return plugin.Plugin._retry_unsent_pushes(self, now)


class TestPushOrKeep(unittest.TestCase):

    def test_a_message_that_goes_is_not_kept(self):
        owner = _Owner()
        with patch.object(plugin, "log"):
            self.assertIs(plugin._push_or_keep(owner, "k", "Title", "Body."), True)
        self.assertEqual(owner.store["unsent_pushes"], [])
        self.assertEqual(owner.saved, 0)

    def test_a_message_that_does_not_go_is_kept_and_saved(self):
        owner = _Owner(answers=[False])
        with patch.object(plugin, "log") as logged, \
                patch.object(plugin.time, "time", return_value=NOW):
            self.assertIs(plugin._push_or_keep(owner, "k", "Title", "Body.", priority="1"),
                          False)
        self.assertEqual(owner.store["unsent_pushes"], [_entry("k", "Title", "Body.", "1")])
        self.assertEqual(owner.saved, 1)                  # so a restart does not lose it
        self.assertEqual(owner.store["last_unsent_push_try"], NOW)
        said = _lines(logged, "did not go")
        self.assertEqual(len(said), 1)
        _is_plain(self, said[0])

    def test_a_save_that_fails_does_not_lose_the_message_or_raise(self):
        owner = _Owner(answers=[False])
        owner._save_accumulators = MagicMock(side_effect=OSError("disk full"))
        with patch.object(plugin, "log") as logged:
            self.assertIs(plugin._push_or_keep(owner, "k", "Title", "Body."), False)
        self.assertEqual(len(owner.store["unsent_pushes"]), 1)
        self.assertEqual(len(_lines(logged, "could not be saved", level="WARNING")), 1)


class TestTheRetry(unittest.TestCase):

    def _retry(self, owner, now=NOW + 1800):
        with patch.object(plugin, "log") as logged:
            owner._retry_unsent_pushes(now)
        return logged

    def test_a_kept_message_is_sent_and_let_go(self):
        owner = _Owner(queue=[_entry("a", "First", "One."), _entry("b", "Second", "Two.", "1")])
        self._retry(owner)
        self.assertEqual(owner.sent, [("First", "One.", "0"), ("Second", "Two.", "1")])
        self.assertEqual(owner.store["unsent_pushes"], [])
        self.assertEqual(owner.saved, 1)

    def test_one_that_still_does_not_go_stays_for_next_time(self):
        owner = _Owner(answers=[True, False],
                       queue=[_entry("a", "First", "One."), _entry("b", "Second", "Two.")])
        self._retry(owner)
        self.assertEqual([i["key"] for i in owner.store["unsent_pushes"]], ["b"])
        self.assertEqual(owner.saved, 1)
        owner.answers = [False]
        self._retry(owner)
        self.assertEqual(owner.saved, 1)                  # nothing changed: no second save
        self._retry(owner)
        self.assertEqual(owner.store["unsent_pushes"], [])

    def test_quiet_hours_hold_an_ordinary_message_without_trying_it(self):
        owner = _Owner(quiet=True, queue=[_entry("a", "Ordinary", "One."),
                                          _entry("b", "Urgent", "Two.", "1")])
        logged = self._retry(owner)
        self.assertEqual(owner.sent, [("Urgent", "Two.", "1")])
        self.assertEqual([i["key"] for i in owner.store["unsent_pushes"]], ["a"])
        self.assertEqual(logged.call_count, 0)            # no line every half hour all night
        owner.quiet = False
        self._retry(owner)
        self.assertEqual(owner.sent[-1], ("Ordinary", "One.", "0"))
        self.assertEqual(owner.store["unsent_pushes"], [])

    def test_a_message_a_day_old_is_dropped_once_with_its_words(self):
        old = _entry("a", "Free hour booked", "I booked your free hour\nfor 1pm.",
                     at=NOW - unsent_pushes.KEEP_FOR_S)
        owner = _Owner(queue=[old])
        logged = self._retry(owner, now=NOW)
        self.assertEqual(owner.sent, [])
        self.assertEqual(owner.store["unsent_pushes"], [])
        self.assertEqual(owner.saved, 1)
        warned = _lines(logged, "has been dropped", level="WARNING")
        self.assertEqual(len(warned), 1)
        self.assertIn('"Free hour booked"', warned[0])
        self.assertIn("I booked your free hour for 1pm.", warned[0])
        _is_plain(self, warned[0])
        self.assertEqual(self._retry(owner, now=NOW).call_count, 0)

    def test_a_damaged_list_is_cleared_and_nothing_raises(self):
        owner = _Owner()
        owner.store["unsent_pushes"] = ["rubbish", {"title": 5}]
        self._retry(owner)
        self.assertEqual(owner.store["unsent_pushes"], [])
        self.assertEqual(owner.sent, [])


class TestTheOnceOnlyMessagesAreKept(unittest.TestCase):

    def _happy(self, answers):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.store = {"happy_hour_notes_sent": []}
        p._save_accumulators = MagicMock()
        p._send_pushover     = MagicMock(side_effect=list(answers))
        p._is_in_quiet_hours = lambda: False
        return p

    def test_a_happy_hour_note_that_does_not_go_is_kept_and_sent_later(self):
        p = self._happy([False, True])
        with patch.object(plugin, "log"), _a_user_key(), _clock_at(MIDDAY):
            p._send_happy_hour_note("sunday-1pm", "Free hour booked",
                                    f"Worth about {POUND}2.88.")
            # The note is marked as written, so it is never written a second time...
            p._send_happy_hour_note("sunday-1pm", "Free hour booked",
                                    f"Worth about {POUND}2.88.")
            self.assertEqual(p._send_pushover.call_count, 1)
            self.assertEqual(p.store["happy_hour_notes_sent"], ["sunday-1pm"])
            # ...but it is not lost: it waits in the list, under a key, not its words.
            kept = p.store["unsent_pushes"]
            self.assertEqual([(i["key"], i["title"], i["body"]) for i in kept],
                             [("happyhour:sunday-1pm", "Free hour booked",
                               f"Worth about {POUND}2.88.")])
            p._retry_unsent_pushes(MIDDAY + 1800)
        self.assertEqual(p._send_pushover.call_count, 2)
        self.assertEqual(p._send_pushover.call_args.args[:2],
                         ("Free hour booked", f"Worth about {POUND}2.88."))
        self.assertEqual(p.store["unsent_pushes"], [])

    def test_a_happy_hour_note_that_goes_is_not_kept(self):
        p = self._happy([True])
        with patch.object(plugin, "log"):
            p._send_happy_hour_note("sunday-1pm", "Free hour booked", "Body.")
        self.assertEqual(p.store.get("unsent_pushes") or [], [])

    def test_a_free_hour_credit_that_does_not_go_is_kept_and_sent_later(self):
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        p = FH.TestDailyCheck._ready(None, [{
            "id": "c1", "posted": today, "amount_p": 779, "title": "Free Electricity Reward",
            "reason": "FREE_ELECTRICITY_REWARD", "reversed": False}])
        p._send_pushover = MagicMock(return_value=False)        # Pushover is switched off
        with patch.object(plugin, "log"), _a_user_key(), _clock_at(MIDDAY):
            p._check_free_hour_credits()
            p._check_free_hour_credits()                        # the ledger says it was told
            self.assertEqual(p._send_pushover.call_count, 1)
            kept = p.store["unsent_pushes"]
            self.assertEqual([i["title"] for i in kept], ["Octopus has paid for the free hours"])
            first_words = p._send_pushover.call_args.args[:2]
            p._send_pushover = MagicMock(return_value=True)
            p._retry_unsent_pushes(MIDDAY + 1800)
        p._send_pushover.assert_called_once()
        self.assertEqual(p._send_pushover.call_args.args[:2], first_words)
        self.assertEqual(p.store["unsent_pushes"], [])


class TestTheUnsentListSurvivesARestart(TK._RealPlugin):

    def _restart(self):
        self.p.store["unsent_pushes"] = []
        self.p._load_accumulators()

    def test_it_is_saved_and_comes_back(self):
        p = self.p
        p.data_dir = self.dd
        kept = [_entry("happyhour:sunday", "Free hour booked", f"Worth about {POUND}2.88."),
                _entry("freehour:paid", "Octopus has paid for the free hours", "Body.", "0")]
        p.store["unsent_pushes"] = list(kept)
        p._save_accumulators()
        self._restart()
        self.assertEqual(p.store["unsent_pushes"], kept)

    def test_it_comes_back_whatever_day_the_file_was_saved_on(self):
        p = self.p
        p.data_dir = self.dd
        p.store["unsent_pushes"] = [_entry()]
        p._save_accumulators()
        path = os.path.join(self.dd, "accumulators.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["today_date"] = "2020-01-01"
        data["unsent_pushes"].append({"title": "damaged"})
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self._restart()
        self.assertEqual(p.store["unsent_pushes"], [_entry()])

    def test_a_new_plugin_starts_with_none(self):
        self.assertEqual(self.p.store["unsent_pushes"], [])


class TestTheTickRetriesEveryHalfHour(TK._TickBase):

    def setUp(self):
        super().setUp()
        self.p._retry_unsent_pushes = MagicMock(name="_retry_unsent_pushes")

    def test_nothing_kept_nothing_run(self):
        for seconds in (0, 1800, 3600):
            self.p._tick(TK.NOW + seconds)
        self.p._retry_unsent_pushes.assert_not_called()

    def test_a_kept_message_is_tried_each_half_hour_and_not_each_tick(self):
        p = self.p
        p.store["unsent_pushes"]        = [_entry()]
        p.store["last_unsent_push_try"] = TK.NOW          # just failed: wait the interval
        for seconds in range(0, 1800, 10):
            p._tick(TK.NOW + seconds)
        p._retry_unsent_pushes.assert_not_called()
        p._tick(TK.NOW + plugin.UNSENT_PUSH_RETRY_INTERVAL)
        p._retry_unsent_pushes.assert_called_once_with(TK.NOW + 1800)
        for seconds in range(1810, 3600, 10):
            p._tick(TK.NOW + seconds)
        p._retry_unsent_pushes.assert_called_once()
        p._tick(TK.NOW + 3600)
        self.assertEqual(p._retry_unsent_pushes.call_count, 2)

    def test_a_retry_that_raises_does_not_stop_the_stages_after_it(self):
        p = self.p
        p.store["unsent_pushes"] = [_entry()]
        p._retry_unsent_pushes.side_effect = RuntimeError("boom")
        p._tick(TK.NOW)
        p._check_happy_hour_overrun.assert_called_once()
        self.assertEqual(len(TK._errors(p.logger, "unsent Pushover retry")), 1)


# ================================================================
# Findings 78 and 127 - the manual actions read the inverter's answer
# ================================================================

class _RefusingModbus(FS._FakeModbus):
    """An inverter that answers no to every command."""

    def force_charge(self, watts, cutoff_soc=None, pv_first=False):
        return False

    def night_export(self, watts):
        return False

    def daytime_export(self, watts):
        return False

    def set_self_consumption(self):
        return False

    def return_to_local(self):
        return False


def _action(**props):
    action = MagicMock()
    action.props = props
    return action


def _action_plugin(modbus=None, **store):
    p = FS._mk_plugin()
    p.flux_executor = FS._FakeExecutor(owns=False)
    p.modbus = modbus
    p._hand_back_confirmed = MagicMock()
    p.store.update(store)
    return p


FORCE_ACTIONS = (("actionForceGridImport", "Force Grid Import",
                  {"powerKw": "5", "targetSocPct": "80"}),
                 ("actionForceExport", "Force Grid Export", {"powerKw": "5"}),
                 ("actionForceDaytimeExport", "Force Daytime Export", {}))


class TestAForceActionThatFailsSaysSoAndLetsFluxBackIn(unittest.TestCase):

    def test_a_refused_command_warns_and_puts_the_stand_down_back(self):
        for name, said, props in FORCE_ACTIONS:
            with self.subTest(action=name):
                p = _action_plugin(_RefusingModbus())
                stamp = time.time() - 3600.0
                p.store["flux_preempted_at"] = stamp
                with patch.object(plugin, "log") as logged:
                    getattr(p, name)(_action(**props))
                warned = _lines(logged, "did not take effect", level="WARNING")
                self.assertEqual(len(warned), 1)
                self.assertIn(said, warned[0])
                self.assertIn("refused the command or did not answer", warned[0])
                _is_plain(self, warned[0])
                self.assertEqual(p.store["flux_manual_preempt"], "")
                self.assertEqual(p.store["flux_preempted_at"], stamp)
                self.assertNotIn("flux_manual_preempt_at", p.store)
                self.assertFalse(p.store["import_active"])
                self.assertFalse(p.store["export_active"])

    def test_no_connection_is_said_as_no_connection(self):
        for name, said, props in FORCE_ACTIONS:
            with self.subTest(action=name):
                p = _action_plugin(None)
                with patch.object(plugin, "log") as logged:
                    getattr(p, name)(_action(**props))
                warned = _lines(logged, "did not take effect", level="WARNING")
                self.assertEqual(len(warned), 1)
                self.assertIn("no connection to the inverter", warned[0])
                self.assertEqual(p.store["flux_manual_preempt"], "")

    def test_a_command_that_takes_still_stands_flux_down(self):
        for name, _said, props in FORCE_ACTIONS:
            with self.subTest(action=name):
                p = _action_plugin(FS._FakeModbus())
                with patch.object(plugin, "log") as logged:
                    getattr(p, name)(_action(**props))
                self.assertEqual(_lines(logged, "did not take effect"), [])
                self.assertNotEqual(p.store["flux_manual_preempt"], "")
                self.assertFalse(p._flux_may_claim())


class TestTheHandBackActionsReadTheAnswer(unittest.TestCase):

    def test_an_unconfirmed_self_consumption_warns_and_is_asked_again(self):
        p = _action_plugin(_RefusingModbus(), export_active=True)
        with patch.object(plugin, "log") as logged:
            p.actionSetSelfConsumption(_action())
        warned = _lines(logged, "Set Self-Consumption was not confirmed", level="WARNING")
        self.assertEqual(len(warned), 1)
        _is_plain(self, warned[0])
        self.assertTrue(p.store["vpp_handback_pending"])     # the tick asks again
        self.assertFalse(p.store["export_active"])
        self.assertFalse(p.store["import_active"])

    def test_a_confirmed_self_consumption_says_nothing_more(self):
        p = _action_plugin(FS._FakeModbus(), export_active=True)
        with patch.object(plugin, "log") as logged:
            p.actionSetSelfConsumption(_action())
        self.assertEqual(_lines(logged, "", level="WARNING"), [])
        self.assertFalse(p.store.get("vpp_handback_pending"))

    def test_an_unconfirmed_return_to_local_warns(self):
        p = _action_plugin(_RefusingModbus(), import_active=True)
        with patch.object(plugin, "log") as logged:
            p.actionReturnToLocalEms(_action())
        warned = _lines(logged, "Return to Local EMS was not confirmed", level="WARNING")
        self.assertEqual(len(warned), 1)
        _is_plain(self, warned[0])
        self.assertFalse(p.store["import_active"])

    def test_a_confirmed_return_to_local_says_nothing_more(self):
        p = _action_plugin(FS._FakeModbus())
        with patch.object(plugin, "log") as logged:
            p.actionReturnToLocalEms(_action())
        self.assertEqual(_lines(logged, "", level="WARNING"), [])

    def test_with_no_connection_each_says_it_was_not_sent(self):
        for name, said in (("actionSetSelfConsumption", "Set Self-Consumption was not sent"),
                           ("actionReturnToLocalEms", "Return to Local EMS was not sent")):
            with self.subTest(action=name):
                p = _action_plugin(None)
                with patch.object(plugin, "log") as logged:
                    getattr(p, name)(_action())
                warned = _lines(logged, said, level="WARNING")
                self.assertEqual(len(warned), 1)
                _is_plain(self, warned[0])


# ================================================================
# Finding 87 - exportStopped fires on every path that stops an export
# ================================================================

def _fired(p, event_id):
    return [c for c in p._trigger_event.call_args_list if c.args[:1] == (event_id,)]


class TestExportStoppedFiresWhateverStoppedIt(unittest.TestCase):

    def test_the_helper(self):
        owner = MagicMock()
        plugin._note_export_stopped(owner, False)
        owner._trigger_event.assert_not_called()
        plugin._note_export_stopped(owner, None)
        owner._trigger_event.assert_not_called()
        plugin._note_export_stopped(owner, True)
        owner._trigger_event.assert_called_once_with("exportStopped")
        plugin._note_export_stopped(object(), True)          # no trigger store: no raise

    def _manager(self, action, **store):
        from battery_manager import Decision
        p, _decision = tp.TestSavingSessionEndHandsBackOnce._mk(None)
        p.store["saving_session_export_active"] = False
        p.store.update(store)
        with patch.object(plugin, "log"):
            p._act_on_decision(Decision(action=action, reason="test"))
        return p

    def test_an_export_that_reached_its_target(self):
        p = self._manager(plugin.ACTION_SELF_CONSUMPTION)
        self.assertFalse(p.store["export_active"])
        self.assertEqual(len(_fired(p, "exportStopped")), 1)

    def test_a_flood_prevention_export_that_reached_its_target(self):
        p = self._manager(plugin.ACTION_SELF_CONSUMPTION, flood_prev_target_soc=95.0)
        self.assertEqual(len(_fired(p, "exportStopped")), 1)
        self.assertEqual(len(_fired(p, "floodPreventionStopped")), 1)

    def test_the_stop_export_decision_still_fires_it_once(self):
        p = self._manager(plugin.ACTION_STOP_EXPORT)
        self.assertEqual(len(_fired(p, "exportStopped")), 1)

    def test_nothing_is_fired_when_no_export_was_running(self):
        for action in (plugin.ACTION_SELF_CONSUMPTION, plugin.ACTION_STOP_EXPORT):
            with self.subTest(action=action):
                p = self._manager(action, export_active=False)
                self.assertEqual(_fired(p, "exportStopped"), [])

    def _vpp_end(self, exporting):
        case = tp.TestVppHandbackConfirmation("test_confirmed_handback_leaves_no_pending_flag")
        p = case._p()
        p.store["export_active"] = exporting
        with patch.object(plugin, "log"), patch.object(plugin, "vpp_log"):
            p._end_vpp_export(datetime.now(UTC), {})
        return p

    def test_the_end_of_an_axle_window_that_was_exporting(self):
        p = self._vpp_end(True)
        self.assertEqual(len(_fired(p, "vppEnded")), 1)
        self.assertEqual(len(_fired(p, "exportStopped")), 1)

    def test_a_window_that_started_no_export_of_its_own_stops_none(self):
        p = self._vpp_end(False)
        self.assertEqual(len(_fired(p, "vppEnded")), 1)
        self.assertEqual(_fired(p, "exportStopped"), [])

    def test_a_manual_action_that_takes_over_from_an_export(self):
        for name, props in (("actionForceGridImport", {"powerKw": "5", "targetSocPct": "80"}),
                            ("actionSetSelfConsumption", {}),
                            ("actionReturnToLocalEms", {})):
            for exporting in (True, False):
                with self.subTest(action=name, exporting=exporting):
                    p = _action_plugin(FS._FakeModbus(), export_active=exporting)
                    with patch.object(plugin, "log"):
                        getattr(p, name)(_action(**props))
                    self.assertFalse(p.store["export_active"])
                    self.assertEqual(len(_fired(p, "exportStopped")), 1 if exporting else 0)

    def test_a_pause_that_stops_an_export(self):
        for exporting in (True, False):
            with self.subTest(exporting=exporting):
                p = FS._mk_plugin()
                p.store["vpp_state"]     = "idle"
                p.store["export_active"] = exporting
                with patch.object(plugin, "log"):
                    p._disengage_to_safe_baseline("Pause")
                self.assertFalse(p.store["export_active"])
                self.assertEqual(len(_fired(p, "exportStopped")), 1 if exporting else 0)

    def _import_start(self, exporting, scheduled):
        """A grid charge the manager starts, by decision or by its schedule, as
        test_both_manager_import_paths_record_the_purchase drives them."""
        case = FS.TestDayRateImportStopsThePeakExport(
            "test_both_manager_import_paths_record_the_purchase")
        p, when = case._at((11, 30), soc=25.0)
        p.modbus = MagicMock()
        p.modbus.force_charge.return_value = True
        p._note_day_rate_import = MagicMock()
        p.store["export_active"] = exporting
        with patch.object(plugin, "log"):
            if scheduled:
                p._flux_owns_cheap_window = MagicMock(return_value=False)
                p._scheduled_import_missed_its_window = MagicMock(return_value=False)
                p.store["import_scheduled_time"] = when.astimezone(UTC) - timedelta(minutes=1)
                p.store["import_target_soc"]     = 40.0
                p._check_scheduled_import_impl()
            else:
                p._act_on_decision(MagicMock(action=plugin.ACTION_START_IMPORT,
                                             power_watts=10000, target_soc_pct=40.0,
                                             reason="test"))
        self.assertTrue(p.store["import_active"])
        self.assertFalse(p.store["export_active"])
        return p

    def test_a_grid_charge_that_takes_over_from_an_export(self):
        for scheduled in (False, True):
            for exporting in (True, False):
                with self.subTest(scheduled=scheduled, exporting=exporting):
                    p = self._import_start(exporting, scheduled)
                    self.assertEqual(len(_fired(p, "exportStopped")),
                                     1 if exporting else 0)

    def test_a_force_import_that_fails_leaves_the_export_and_fires_nothing(self):
        p = _action_plugin(_RefusingModbus(), export_active=True)
        with patch.object(plugin, "log"):
            p.actionForceGridImport(_action(powerKw="5", targetSocPct="80"))
        self.assertTrue(p.store["export_active"])
        self.assertEqual(_fired(p, "exportStopped"), [])


# ================================================================
# Findings 81, 88 and 90 - a preference changed at run time goes to disk at once
# ================================================================

class TestThePrefsAreWrittenStraightAway(unittest.TestCase):

    def test_the_helper_never_raises(self):
        owner = MagicMock()
        with patch.object(plugin, "log") as logged:
            self.assertIs(plugin._save_prefs_now(owner, "The setting"), True)
            self.assertEqual(logged.call_count, 0)
            owner.savePluginPrefs.side_effect = OSError("disk full")
            self.assertIs(plugin._save_prefs_now(owner, "The setting"), False)
        warned = _lines(logged, "The setting could not be written", level="WARNING")
        self.assertEqual(len(warned), 1)
        _is_plain(self, warned[0])

    def _toggler(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.debug             = False
        p.timestamp_enabled = True
        p._ts_filter        = MagicMock()
        p.pluginDisplayName = "Test"
        p.pluginPrefs       = {}
        p.at_save           = []
        p.savePluginPrefs   = MagicMock(side_effect=lambda: p.at_save.append(dict(p.pluginPrefs)))
        return p

    def test_the_debug_toggle_is_written_with_its_new_value(self):
        p = self._toggler()
        with patch.object(plugin, "log"):
            self.assertTrue(p.menuToggleDebug())
            self.assertEqual(p.at_save, [{"showDebugInfo": True}])
            self.assertTrue(p.menuToggleDebug())
        self.assertEqual(p.at_save[-1], {"showDebugInfo": False})
        self.assertEqual(p.savePluginPrefs.call_count, 2)

    def test_the_timestamp_toggle_is_written_with_its_new_value(self):
        p = self._toggler()
        with DL._indigo_with(), patch.object(plugin, "log"):
            self.assertTrue(p.menuToggleTimestamps())
        self.assertEqual(p.at_save, [{"timestampEnabled": False}])
        self.assertFalse(p._ts_filter.enabled)

    def test_a_write_that_fails_does_not_stop_either_toggle(self):
        p = self._toggler()
        p.savePluginPrefs.side_effect = OSError("disk full")
        with DL._indigo_with(), patch.object(plugin, "log") as logged:
            self.assertTrue(p.menuToggleDebug())
            self.assertTrue(p.menuToggleTimestamps())
        self.assertTrue(p.debug)
        self.assertFalse(p.timestamp_enabled)
        self.assertEqual(len(_lines(logged, "could not be written", level="WARNING")), 2)


class TestTheDayRateMarkIsWrittenStraightAway(unittest.TestCase):
    """The mark that stops Flux selling day-rate energy at 4pm lived in memory
    until a clean stop, so a crash before the peak forgot it."""

    def _case(self, hhmm):
        case = FS.TestDayRateImportStopsThePeakExport(
            "test_a_morning_import_is_recorded_as_day_rate")
        p, when = case._at(hhmm, soc=25.0)
        p.savePluginPrefs = MagicMock()
        return case, p, when

    def test_a_day_rate_import_writes_the_mark_to_disk_once(self):
        case, p, when = self._case((11, 30))
        seen = []
        p.savePluginPrefs.side_effect = lambda: seen.append(
            p.pluginPrefs.get("dayRateImportDate"))
        with patch.object(plugin, "log"):
            case._call_at(p, when, p._note_day_rate_import)
            self.assertEqual(seen, ["2026-09-16"])            # the mark was set first
            case._call_at(p, when, p._note_day_rate_import)   # the same day again
        self.assertEqual(p.savePluginPrefs.call_count, 1)

    def test_a_cheap_window_import_writes_nothing(self):
        case, p, when = self._case((3, 0))
        with patch.object(plugin, "log"):
            case._call_at(p, when, p._note_day_rate_import)
        p.savePluginPrefs.assert_not_called()

    def test_a_write_that_fails_keeps_the_mark_and_does_not_stop_the_import(self):
        case, p, when = self._case((11, 30))
        p.savePluginPrefs.side_effect = OSError("disk full")
        with patch.object(plugin, "log") as logged:
            case._call_at(p, when, p._note_day_rate_import)   # must not raise
            self.assertTrue(case._call_at(p, when, p._day_rate_import_today))
        self.assertEqual(p.pluginPrefs["dayRateImportDate"], "2026-09-16")
        self.assertEqual(len(_lines(logged, "could not be written", level="WARNING")), 1)


# ================================================================
# Audit of batch D, point 2 - a kept message must be true when it is read
# ================================================================

def _epoch(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=LONDON).timestamp()


class TestWhatAKeptEntryMayCarry(unittest.TestCase):

    def test_an_entry_with_nothing_extra_is_what_it_always_was(self):
        q = unsent_pushes.add([], "a", "Title", "Body.", "0", NOW)
        self.assertEqual(q, [_entry("a", "Title", "Body.")])
        q = unsent_pushes.add([], "a", "Title", "Body.", "0", NOW,
                              kind="", day="", until=None, late_title="", late_body="")
        self.assertEqual(q, [_entry("a", "Title", "Body.")])

    def test_the_kind_the_day_the_limit_and_the_late_words_are_kept(self):
        q = unsent_pushes.add([], "a", "Title", "Body.", "0", NOW, kind="booked",
                              day="2026-12-06", until=NOW + 60.0,
                              late_title="Late title", late_body="Late body.")
        entry = dict(_entry("a", "Title", "Body."), kind="booked", day="2026-12-06",
                     until=NOW + 60.0, late_title="Late title", late_body="Late body.")
        self.assertEqual(q, [entry])
        self.assertEqual(unsent_pushes.clean(json.loads(json.dumps(q))), [entry])

    def test_a_malformed_extra_is_left_out_and_the_message_is_kept(self):
        raw = dict(_entry(), kind=5, day=None, until="soon", late_title=["x"],
                   late_body=3, written=float("nan"))
        self.assertEqual(unsent_pushes.clean([raw]), [_entry()])
        raw = dict(_entry(), until=True)
        self.assertEqual(unsent_pushes.clean([raw]), [_entry()])

    def test_newer_words_under_the_same_key_say_when_they_were_written(self):
        q = unsent_pushes.add([], "a", "Title", "Old.", "0", NOW)
        self.assertEqual(unsent_pushes.written_at(q[0]), NOW)
        q = unsent_pushes.add(q, "a", "Title", "New.", "0", NOW + 7200.0)
        self.assertEqual(q[0]["at"], NOW)                 # it has waited since the first
        self.assertEqual(unsent_pushes.written_at(q[0]), NOW + 7200.0)

    def test_a_message_past_its_limit_is_stale_and_one_with_no_limit_never_is(self):
        self.assertFalse(unsent_pushes.stale(_entry(), NOW + 10 ** 9))
        limited = dict(_entry(), until=NOW + 60.0)
        self.assertFalse(unsent_pushes.stale(limited, NOW + 59.0))
        self.assertTrue(unsent_pushes.stale(limited, NOW + 60.0))

    def test_taking_entries_out(self):
        q = [_entry("a"), dict(_entry("b"), kind="hold"), _entry("c")]
        kept, removed = unsent_pushes.without(q, lambda item: item.get("kind") == "hold")
        self.assertEqual([i["key"] for i in kept], ["a", "c"])
        self.assertEqual([i["key"] for i in removed], ["b"])


class TestTheWordsALateMessageGoesWith(unittest.TestCase):

    def _words(self, item, now):
        title, body = unsent_pushes.words_for(item, now, LONDON, plugin._clock_words)
        _is_plain(self, title, sentence=False)
        _is_plain(self, body)
        return title, body

    def test_on_the_day_it_was_written_it_goes_as_written(self):
        item = dict(_entry("a", "Booked for tomorrow", "It is tomorrow.",
                           at=_epoch(2026, 12, 5, 9, 0)),
                    late_title="Booked for Sunday", late_body="It is on Sunday 6 December.")
        self.assertEqual(self._words(item, _epoch(2026, 12, 5, 23, 59)),
                         ("Booked for tomorrow", "It is tomorrow."))

    def test_on_a_later_day_it_goes_in_its_late_words_and_says_when_it_was_written(self):
        item = dict(_entry("a", "Booked for tomorrow", "It is tomorrow.",
                           at=_epoch(2026, 12, 5, 23, 30)),
                    late_title="Booked for Sunday", late_body="It is on Sunday 6 December.")
        self.assertEqual(self._words(item, _epoch(2026, 12, 6, 7, 0)),
                         ("Booked for Sunday",
                          "Written at 11:30pm on Saturday. It is on Sunday 6 December."))

    def test_a_message_with_no_late_words_still_says_when_it_was_written(self):
        item = _entry("a", "Octopus has paid", "Octopus has credited the account.",
                      at=_epoch(2026, 12, 5, 12, 0))
        self.assertEqual(self._words(item, _epoch(2026, 12, 6, 8, 0)),
                         ("Octopus has paid",
                          "Written at midday on Saturday. Octopus has credited the account."))

    def test_the_day_is_the_london_day_in_summer_too(self):
        # 11:30pm BST on Saturday 4 July is 22:30 UTC; half past midnight BST on
        # Sunday is 23:30 UTC, still Saturday by the UTC calendar.
        item = _entry("a", "Title", "Body.", at=_epoch(2026, 7, 4, 23, 30))
        self.assertEqual(self._words(item, _epoch(2026, 7, 4, 23, 45))[1], "Body.")
        self.assertEqual(self._words(item, _epoch(2026, 7, 5, 0, 30))[1],
                         "Written at 11:30pm on Saturday. Body.")

    def test_newer_words_are_dated_from_when_they_were_written(self):
        q = unsent_pushes.add([], "a", "Title", "Old.", "0", _epoch(2026, 12, 4, 20, 0))
        q = unsent_pushes.add(q, "a", "Title", "New.", "0", _epoch(2026, 12, 5, 10, 0))
        self.assertEqual(self._words(q[0], _epoch(2026, 12, 5, 11, 0))[1], "New.")

    def test_with_no_time_zone_it_goes_as_written(self):
        item = _entry("a", "Title", "Body.", at=_epoch(2026, 12, 5, 23, 30))
        self.assertEqual(unsent_pushes.words_for(item, _epoch(2026, 12, 6, 7, 0), None,
                                                 plugin._clock_words), ("Title", "Body."))


SATURDAY_NIGHT = fs.local_wall(LONDON, HH.SUNDAY - timedelta(days=1), fs.time(23, 30))
SUNDAY_7AM     = fs.local_wall(LONDON, HH.SUNDAY, fs.time(7, 0))


def _kept(p):
    return unsent_pushes.clean(p.store.get("unsent_pushes"))


class _HappyHourKept(unittest.TestCase):
    """The Happy Hour harness with a Pushover that does not go until told to."""

    def setUp(self):
        for cm in (_a_user_key(),):
            cm.start()
            self.addCleanup(cm.stop)

    def _plugin(self, pv_kwh=8.0):
        p = HH._mk(pv_kwh=pv_kwh)
        p._send_pushover = MagicMock(return_value=False)
        return p

    def _retry(self, p, when, sends=True):
        """One retry pass at `when` (a datetime). Returns (the log, what was sent)."""
        p._send_pushover = MagicMock(return_value=sends)
        with patch.object(plugin, "log") as logged, _clock_at(when.timestamp()):
            p._retry_unsent_pushes(when.timestamp())
        return logged, [c.args[:2] for c in p._send_pushover.call_args_list]


class TestABookingNoteThatGoesLate(_HappyHourKept):

    def _booked_on_saturday_night(self):
        p = self._plugin()
        data = {"token_balance": 7, "events": HH._slot_events()}
        with patch.object(plugin, "log"), _clock_at(SATURDAY_NIGHT.timestamp()):
            p._auto_book_happy_hours(data, SATURDAY_NIGHT)
        self.assertEqual(p._send_pushover.call_args.args[0],
                         "Free electricity booked for tomorrow")
        return p

    def test_what_is_kept_says_what_it_is_and_which_day_it_is_about(self):
        p = self._booked_on_saturday_night()
        (item,) = _kept(p)
        self.assertEqual(item["key"], f"happyhour:booked:{HH.SUNDAY}:EVENT_13,EVENT_14")
        self.assertEqual((item["kind"], item["day"]), ("booked", str(HH.SUNDAY)))
        self.assertEqual(item["at"], SATURDAY_NIGHT.timestamp())
        self.assertEqual(item["until"],
                         fs.local_wall(LONDON, HH.SUNDAY, fs.time(15, 0)).timestamp())

    def test_sent_the_same_night_it_still_says_tomorrow(self):
        p = self._booked_on_saturday_night()
        _logged, sent = self._retry(p, SATURDAY_NIGHT + timedelta(minutes=20))
        self.assertEqual(sent[0][0], "Free electricity booked for tomorrow")
        self.assertIn("booked for tomorrow, from 1pm to 3pm.", sent[0][1])
        self.assertNotIn("Written at", sent[0][1])
        self.assertEqual(_kept(p), [])

    def test_sent_on_the_day_itself_it_names_the_day_and_says_when_it_was_written(self):
        p = self._booked_on_saturday_night()
        _logged, sent = self._retry(p, SUNDAY_7AM)
        ((title, body),) = sent
        self.assertEqual(title, "Free electricity booked for Sunday")
        self.assertTrue(body.startswith(
            "Written at 11:30pm on Saturday. Two free hours are booked for Sunday 27 "
            "September, from 1pm to 3pm."), body)
        self.assertNotIn("tomorrow", title + body)
        self.assertNotIn("today", title + body)
        _is_plain(self, title, sentence=False)
        _is_plain(self, body)
        self.assertEqual(_kept(p), [])

    def test_once_the_free_hours_are_over_it_is_dropped_with_one_line_and_not_sent(self):
        p = self._booked_on_saturday_night()
        after = fs.local_wall(LONDON, HH.SUNDAY, fs.time(15, 0))
        logged, sent = self._retry(p, after)
        self.assertEqual(sent, [])
        self.assertEqual(_kept(p), [])
        said = _lines(logged, "is not sent late")
        self.assertEqual(len(said), 1)
        self.assertIn("the free hours it is about are over", said[0])
        self.assertEqual(logged.call_args_list[0].kwargs.get("level"), None)   # INFO
        _is_plain(self, said[0])
        p._save_accumulators.assert_called()


class TestAHoldNoteThatGoesLate(_HappyHourKept):

    def _held(self, when=SATURDAY_NIGHT):
        p = self._plugin(pv_kwh=40.0)
        data = {"token_balance": 7, "events": HH._slot_events()}
        with patch.object(plugin, "log"), _clock_at(when.timestamp()):
            p._auto_book_happy_hours(data, when)
        return p, data

    def test_it_is_kept_as_a_hold_note_for_its_day(self):
        p, _data = self._held()
        (item,) = _kept(p)
        self.assertEqual((item["kind"], item["day"]), ("hold", str(HH.SUNDAY)))
        self.assertEqual(item["until"],
                         fs.local_wall(LONDON, HH.SUNDAY, fs.time(0, 0)).timestamp())
        self.assertEqual(item["title"], "Keeping your free hours for a duller day than tomorrow")
        self.assertEqual(item["late_title"],
                         "Keeping your free hours for a duller day than Sunday")
        self.assertIn("opened bookings for Sunday 27 September.", item["late_body"])

    def test_it_is_dropped_once_the_day_it_is_about_has_begun(self):
        p, _data = self._held()
        logged, sent = self._retry(p, fs.local_wall(LONDON, HH.SUNDAY, fs.time(0, 30)))
        self.assertEqual(sent, [])
        self.assertEqual(_kept(p), [])
        said = _lines(logged, "is not sent late")
        self.assertEqual(len(said), 1)
        self.assertIn("the day it is about has begun", said[0])
        _is_plain(self, said[0])

    def test_written_two_days_ahead_and_sent_the_day_before_it_names_the_day(self):
        friday = fs.local_wall(LONDON, HH.SUNDAY - timedelta(days=2), fs.time(23, 30))
        p, _data = self._held(friday)
        self.assertIn("Sunday", _kept(p)[0]["title"])
        _logged, sent = self._retry(p, friday + timedelta(hours=9))
        ((title, body),) = sent
        self.assertEqual(title, "Keeping your free hours for a duller day than Sunday")
        self.assertTrue(body.startswith("Written at 11:30pm on Friday. Octopus have "
                                        "opened bookings for Sunday 27 September."), body)

    def test_a_booking_for_that_day_takes_the_kept_hold_note_away(self):
        p, data = self._held()
        p.latest_forecast_data["_hourly_p50_ahead"] = HH._buckets(HH.SUNDAY, 8.0)
        later = SATURDAY_NIGHT + timedelta(minutes=20)
        with patch.object(plugin, "log") as logged, _clock_at(later.timestamp()):
            p._auto_book_happy_hours(data, later)
        self.assertEqual([i["kind"] for i in _kept(p)], ["booked"])
        said = _lines(logged, "is not sent late")
        self.assertEqual(len(said), 1)
        self.assertIn("the plan for that day has changed", said[0])
        _is_plain(self, said[0])


class TestAReminderAndAResultThatGoLate(_HappyHourKept):

    def _reminded(self):
        p = self._plugin()
        data = {"events": HH._slot_events(joined=(13, 14))}
        eight = fs.local_wall(LONDON, HH.SUNDAY, fs.time(8, 30))
        with patch.object(plugin, "log"), _clock_at(eight.timestamp()):
            p._happy_hour_morning_note(data, eight)
        return p

    def test_a_reminder_sent_later_the_same_morning_goes_as_written(self):
        p = self._reminded()
        (item,) = _kept(p)
        self.assertEqual((item["kind"], item["day"]), ("reminder", str(HH.SUNDAY)))
        _logged, sent = self._retry(p, fs.local_wall(LONDON, HH.SUNDAY, fs.time(11, 0)))
        self.assertEqual(sent[0][0], "Free electricity from 1pm to 3pm today")
        self.assertNotIn("Written at", sent[0][1])

    def test_a_reminder_is_dropped_once_the_hours_are_over(self):
        p = self._reminded()
        logged, sent = self._retry(p, fs.local_wall(LONDON, HH.SUNDAY, fs.time(15, 0)))
        self.assertEqual(sent, [])
        self.assertEqual(_kept(p), [])
        self.assertEqual(len(_lines(logged, "the free hours it is about are over")), 1)

    def test_a_result_note_sent_the_next_day_says_when_it_was_written(self):
        p = self._plugin()
        one = fs.local_wall(LONDON, HH.SUNDAY, fs.time(13, 0))
        after = one + timedelta(hours=1, minutes=5)
        with patch.object(plugin, "log"), _clock_at(after.timestamp()):
            p._note_happy_hour_span({"start": one.isoformat(),
                                     "end": (one + timedelta(hours=1)).isoformat()})
            p._happy_hour_result_note(9.5, now_utc=after)
        (item,) = _kept(p)
        self.assertEqual((item["kind"], item["day"]), ("result", str(HH.SUNDAY)))
        self.assertNotIn("until", item)
        _logged, sent = self._retry(p, after + timedelta(hours=18))
        ((title, body),) = sent
        self.assertEqual(title, item["title"])
        self.assertTrue(body.startswith("Written at 2:05pm on Sunday. The free electricity "
                                        "from 1pm to 2pm is over."), body)


# ================================================================
# Audit of batch D, point 3 - a kept credit note is keyed on its day and its kind
# ================================================================

def _two_claims(credits):
    """Two Sundays of free hours, both measured, and the account's credits."""
    p = FH._plugin()
    this_week = FH._events(ended_hours_ago=30)
    last_week = [dict(e, id=str(int(e["id"]) + 100),
                      start_at=e["start_at"] - timedelta(days=7),
                      end_at=e["end_at"] - timedelta(days=7)) for e in this_week]
    p._record_free_hour_claims(last_week + this_week)
    p.octopus = MagicMock()
    p.octopus.get_import_kwh_between.return_value = 16.0
    p.octopus.get_account_credits.return_value = credits
    return p


def _credit(cid, amount_p=779):
    return {"id": cid, "posted": datetime.now(UTC).strftime("%Y-%m-%d"), "amount_p": amount_p,
            "title": "Free Electricity Reward", "reason": "FREE_ELECTRICITY_REWARD",
            "reversed": False}


class TestKeptCreditNotesDoNotReplaceEachOther(unittest.TestCase):

    def test_the_notes_carry_their_day_and_their_kind(self):
        p = _two_claims([_credit("c1"), _credit("c2")])
        with p._free_hour_lock:
            ledger = p._load_free_hour_ledger()
        for hours in ledger["claims"].values():
            for hid in hours["hours"]:
                free_hour_credits.set_meter_kwh(ledger, hid, 16.0)
        free_hour_credits.assign_credits(ledger, [_credit("c1"), _credit("c2")],
                                         now=datetime.now(UTC))
        notes = free_hour_credits.notifications(ledger, datetime.now(UTC))
        self.assertEqual(sorted(n["day"] for n in notes), sorted(ledger["claims"]))
        self.assertEqual({n["kind"] for n in notes}, {"paid"})
        self.assertEqual(len({n["title"] for n in notes}), 1)     # the titles repeat

    def test_two_credits_for_different_days_in_one_check_keep_two_entries(self):
        p = _two_claims([_credit("c1"), _credit("c2")])
        p._send_pushover = MagicMock(return_value=False)          # Pushover is off
        with patch.object(plugin, "log"), _a_user_key(), _clock_at(MIDDAY):
            p._check_free_hour_credits()
        self.assertEqual(p._send_pushover.call_count, 2)
        kept = _kept(p)
        self.assertEqual(len(kept), 2)
        days = sorted(FH._ledger(p)["claims"])
        self.assertEqual(sorted(i["key"] for i in kept),
                         [f"freehour:{day}:paid" for day in days])
        self.assertEqual(sorted(i["day"] for i in kept), days)
        self.assertEqual({i["kind"] for i in kept}, {"credit_paid"})
        self.assertNotEqual(kept[0]["body"], kept[1]["body"])
        # Both go later, each once.
        p._send_pushover = MagicMock(return_value=True)
        with patch.object(plugin, "log"), _a_user_key(), _clock_at(MIDDAY + 1800):
            p._retry_unsent_pushes(MIDDAY + 1800)
        self.assertEqual(p._send_pushover.call_count, 2)
        self.assertEqual(_kept(p), [])

    def test_newer_news_about_a_days_credit_takes_the_older_kept_note_away(self):
        """Kept: "paid short". Then the rest arrives. The short note is no longer
        true and must not go after, or instead of, the news that it was paid."""
        p = FH.TestDailyCheck._ready(None, [_credit("c1", 500)])
        p._send_pushover = MagicMock(return_value=False)
        with patch.object(plugin, "log"), _a_user_key(), _clock_at(MIDDAY):
            p._check_free_hour_credits()
        (short,) = _kept(p)
        self.assertTrue(short["key"].endswith(":short"), short["key"])
        p.octopus.get_account_credits.return_value = [_credit("c1", 500), _credit("c2", 280)]
        with patch.object(plugin, "log") as logged, _a_user_key(), _clock_at(MIDDAY + 60):
            p._check_free_hour_credits()
        kept = _kept(p)
        self.assertEqual([i["key"].rsplit(":", 1)[1] for i in kept], ["paid"])
        said = _lines(logged, "is not sent late")
        self.assertEqual(len(said), 1)
        self.assertIn("newer news about that day's credit", said[0])
        _is_plain(self, said[0])


# ================================================================
# Audit of batch D, lesser points - the retry pass and a missing user key
# ================================================================

class TestTheRetryStopsAtTheFirstFailure(unittest.TestCase):

    def test_a_pushover_that_is_off_is_asked_once_a_pass_not_once_a_message(self):
        queue = [_entry(f"k{n}", f"Title {n}", "Body.") for n in range(6)]
        owner = _Owner(answers=[False], queue=queue)
        with patch.object(plugin, "log") as logged:
            owner._retry_unsent_pushes(NOW + 1800)
        self.assertEqual(len(owner.sent), 1)                     # one attempt, not six
        self.assertEqual(owner.store["unsent_pushes"], queue)    # nothing lost, same order
        said = _lines(logged, "still cannot be sent")
        self.assertEqual(len(said), 1)
        self.assertIn("six messages wait", said[0])
        _is_plain(self, said[0])
        self.assertEqual(owner.saved, 0)                         # nothing changed

    def test_the_ones_sent_before_the_failure_are_let_go(self):
        queue = [_entry(f"k{n}", f"Title {n}", "Body.") for n in range(4)]
        owner = _Owner(answers=[True, True, False], queue=queue)
        with patch.object(plugin, "log") as logged:
            owner._retry_unsent_pushes(NOW + 1800)
        self.assertEqual(len(owner.sent), 3)
        self.assertEqual([i["key"] for i in owner.store["unsent_pushes"]], ["k2", "k3"])
        self.assertIn("two messages wait", _lines(logged, "still cannot be sent")[0])

    def test_one_left_is_said_in_the_singular(self):
        owner = _Owner(answers=[False], queue=[_entry("a")])
        with patch.object(plugin, "log") as logged:
            owner._retry_unsent_pushes(NOW + 1800)
        self.assertIn("so one message waits for the next try", _lines(logged, "still")[0])

    def test_quiet_hours_are_not_a_failure_and_do_not_stop_the_pass(self):
        owner = _Owner(quiet=True, queue=[_entry("a", "Ordinary", "One."),
                                          _entry("b", "Urgent", "Two.", "1"),
                                          _entry("c", "Also urgent", "Three.", "2")])
        with patch.object(plugin, "log") as logged:
            owner._retry_unsent_pushes(NOW + 1800)
        self.assertEqual([t for t, _b, _p in owner.sent], ["Urgent", "Also urgent"])
        self.assertEqual(logged.call_count, 0)


class _OwnerWithPrefs(_Owner):
    """An owner whose preferences can be read, so a missing key is known."""

    def __init__(self, user="", **kw):
        super().__init__(**kw)
        self.pluginPrefs = {"pushoverUserToken": user}


class TestNoUserKeyMeansNothingIsKept(unittest.TestCase):

    def test_a_once_only_note_is_not_kept_and_one_line_says_so(self):
        owner = _OwnerWithPrefs(answers=[False, False])
        with patch.object(plugin, "log") as logged, _a_user_key(""):
            self.assertIs(plugin._push_or_keep(owner, "a", "First", "One."), False)
            self.assertIs(plugin._push_or_keep(owner, "b", "Second", "Two."), False)
        self.assertEqual(owner.store["unsent_pushes"], [])
        self.assertEqual(owner.saved, 0)
        self.assertEqual(_lines(logged, "did not go"), [])
        said = _lines(logged, "No Pushover user key is set")
        self.assertEqual(len(said), 1)                           # once, not per message
        self.assertEqual(logged.call_args_list[0].kwargs.get("level"), None)
        _is_plain(self, said[0])

    def test_a_key_in_the_settings_or_in_the_secrets_file_keeps_it(self):
        for user, secret in (("u-prefs", ""), ("", "u-secret")):
            with self.subTest(user=user, secret=secret):
                owner = _OwnerWithPrefs(user=user, answers=[False])
                with patch.object(plugin, "log"), _a_user_key(secret):
                    plugin._push_or_keep(owner, "a", "First", "One.")
                self.assertEqual(len(owner.store["unsent_pushes"]), 1)

    def test_an_owner_whose_settings_cannot_be_read_is_not_taken_to_have_no_key(self):
        owner = _Owner(answers=[False])
        with patch.object(plugin, "log"), _a_user_key(""):
            plugin._push_or_keep(owner, "a", "First", "One.")
        self.assertEqual(len(owner.store["unsent_pushes"]), 1)

    def test_a_list_kept_before_the_key_was_removed_is_let_go_with_no_warning(self):
        old = _entry("a", at=NOW - unsent_pushes.KEEP_FOR_S)      # a day old as well
        owner = _OwnerWithPrefs(queue=[old, _entry("b")])
        with patch.object(plugin, "log") as logged, _a_user_key(""):
            owner._retry_unsent_pushes(NOW + 1800)
            owner._retry_unsent_pushes(NOW + 3600)
        self.assertEqual(owner.sent, [])
        self.assertEqual(owner.store["unsent_pushes"], [])
        self.assertEqual(owner.saved, 1)
        self.assertEqual(_lines(logged, "", level="WARNING"), [])
        said = _lines(logged, "No Pushover user key is set")
        self.assertEqual(len(said), 1)
        self.assertIn("two kept messages cannot be sent and have been let go", said[0])
        _is_plain(self, said[0])


# ================================================================
# Audit of batch D, lesser points - the storm "feed lost" message, and hazard words
# ================================================================

FEED_LOST = "Storm feed lost: the battery reserve is released"


class TestAFeedLostMessageThatDidNotGoIsTriedAgain(unittest.TestCase):

    def _apply(self, stub, level, reason="feed unreachable"):
        with patch.object(plugin, "log") as logged:
            plugin.Plugin._apply_storm_result(stub, level, reason)
        return logged

    def _lost(self, answers):
        return _StormStub({"storm_level": "amber", "storm_alerted_level": "amber",
                           "storm_poll_failures": plugin.STORM_POLL_FAIL_LIMIT - 1},
                          answers=answers)

    def test_it_is_tried_again_at_each_poll_until_it_goes(self):
        stub = self._lost([False, False, True])
        self._apply(stub, None)
        self.assertEqual(stub.store["storm_level"], "none")       # released anyway
        self.assertEqual(stub.store["storm_alerted_level"], "amber")
        self._apply(stub, None)
        self._apply(stub, None)
        self.assertEqual([t for t, _b, _p in stub.sent], [FEED_LOST] * 3)
        self.assertEqual(stub.store["storm_alerted_level"], "none")
        self.assertEqual(stub.saved, 2)          # once when it was owed, once when it went
        self._apply(stub, None)                                   # told: no fourth
        self.assertEqual(len(stub.sent), 3)
        for _title, body, _priority in stub.sent:
            self.assertIn("kept for the amber warning has been released", body)
            _is_plain(self, body)

    def test_one_that_went_first_time_is_not_sent_again(self):
        stub = self._lost([True])
        for _ in range(4):
            self._apply(stub, None)
        self.assertEqual(len(stub.sent), 1)

    def test_when_the_feed_comes_back_first_the_all_clear_goes_and_no_feed_lost_after(self):
        stub = self._lost([False, True])
        self._apply(stub, None)
        self._apply(stub, "none", "no warnings")
        self.assertIn("cleared", stub.sent[-1][0])
        self.assertEqual(stub.store["storm_alerted_level"], "none")
        for _ in range(plugin.STORM_POLL_FAIL_LIMIT + 2):         # the feed goes again
            self._apply(stub, None)
        self.assertEqual(len(stub.sent), 2)

    def test_an_all_clear_that_is_owed_is_not_turned_into_a_feed_lost_message(self):
        """The warning ended and its all-clear did not go; then the feed went
        quiet. No reserve was released for a lost feed, so nothing says one was."""
        stub = _StormStub({"storm_level": "none", "storm_alerted_level": "amber"})
        for _ in range(plugin.STORM_POLL_FAIL_LIMIT + 2):
            self._apply(stub, None)
        self.assertEqual(stub.sent, [])

    def test_what_is_owed_is_saved_and_read_back(self):
        """A restart between two polls must not lose the message."""
        import tempfile
        import threading
        stub = self._lost([False])
        self._apply(stub, None)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger, p.pluginPrefs = MagicMock(), {}
        p.store = {"pv_daily_kwh": 1.0, "grid_import_daily_kwh": 0.0,
                   "grid_export_daily_kwh": 2.0, "home_daily_kwh": 3.0,
                   "peak_soc": 90.0, "min_soc": 40.0, "today_date": "2026-12-06",
                   "pv_lifetime_start_kwh": 100.0, "import_lifetime_start_kwh": 10.0,
                   "export_lifetime_start_kwh": 20.0}
        p.store.update(stub.store)
        p._state_lock = threading.RLock()
        p._save_home_profile = MagicMock()
        with tempfile.TemporaryDirectory() as d:
            p._save_accumulators_locked(os.path.join(d, "accumulators.json"))
            q = plugin.Plugin.__new__(plugin.Plugin)
            q.logger, q.pluginPrefs = MagicMock(), {"siteLocationName": "York"}
            q.store = {}
            q._get_data_dir = lambda: d
            with patch.object(plugin, "log"):
                q._load_accumulators()
        self.assertEqual(q.store.get("storm_alerted_level"), "amber")
        # The restarted plugin sends it at its next failed poll, the first of a new count.
        q._send_pushover = MagicMock(return_value=True)
        q._save_accumulators = MagicMock()
        self._apply(q, None)
        q._send_pushover.assert_called_once()
        self.assertEqual(q._send_pushover.call_args.args[0], FEED_LOST)
        self.assertIn("kept for the amber warning", q._send_pushover.call_args.args[1])
        self.assertEqual(q.store["storm_alerted_level"], "none")


class TestHazardWordsAreSaidOnce(unittest.TestCase):

    def test_a_plural_and_its_singular_are_one_hazard(self):
        words = storm_watch._hazard_words("wind winds gales gale thunderstorms storm storms")
        self.assertEqual(words, ["wind", "gale", "thunderstorm", "storm"])
        self.assertEqual(storm_watch._hazard_words("flood flooding rain"), ["flooding", "rain"])

    def test_two_feeds_that_word_it_differently_make_one_hazard_in_the_message(self):
        reason = _reason(_warning(hazards=("wind",), source="MeteoAlarm"),
                         _warning(hazards=("winds", "rain"), source="Met Office"))
        title, body = plugin._storm_alert_text("yellow", reason, "York", WINTER_NOON, 50)
        self.assertIn("a yellow warning for wind and rain in York", body)
        self.assertNotIn("winds", title + body)
        self.assertEqual(title, "Yellow wind and rain warning: battery kept at 50% or more")


class TestDurationWords(unittest.TestCase):

    def test_a_length_just_under_two_minutes_is_two_minutes(self):
        self.assertEqual(plugin._duration_words(119.6), "2 minutes")
        self.assertEqual(plugin._duration_words(120), "2 minutes")
        self.assertEqual(plugin._duration_words(119.4), "119 seconds")
        self.assertEqual(plugin._duration_words(1), "1 second")
        self.assertEqual(plugin._duration_words(300), "5 minutes")


# ================================================================
# Audit of batch D, lesser points - exportStarted from the two force actions,
# and the two exportStopped call sites that had no test
# ================================================================

EXPORT_ACTIONS = (("actionForceExport", {"powerKw": "5"}),
                  ("actionForceDaytimeExport", {}))


class TestAForcedExportFiresExportStarted(unittest.TestCase):

    def test_the_helper_fires_only_for_an_export_that_was_not_already_running(self):
        owner = MagicMock()
        plugin._note_export_started(owner, True)
        owner._trigger_event.assert_not_called()
        plugin._note_export_started(owner, False)
        owner._trigger_event.assert_called_once_with("exportStarted")
        plugin._note_export_started(object(), False)        # no trigger store: no raise

    def test_a_forced_export_that_takes_fires_it_once(self):
        for name, props in EXPORT_ACTIONS:
            with self.subTest(action=name):
                p = _action_plugin(FS._FakeModbus())
                with patch.object(plugin, "log"):
                    getattr(p, name)(_action(**props))
                self.assertTrue(p.store["export_active"])
                self.assertEqual(len(_fired(p, "exportStarted")), 1)
                self.assertEqual(_fired(p, "exportStopped"), [])

    def test_forcing_an_export_while_one_runs_fires_nothing_more(self):
        for name, props in EXPORT_ACTIONS:
            with self.subTest(action=name):
                p = _action_plugin(FS._FakeModbus(), export_active=True)
                with patch.object(plugin, "log"):
                    getattr(p, name)(_action(**props))
                self.assertTrue(p.store["export_active"])
                self.assertEqual(_fired(p, "exportStarted"), [])

    def test_a_forced_export_that_fails_fires_nothing(self):
        for name, props in EXPORT_ACTIONS:
            with self.subTest(action=name):
                p = _action_plugin(_RefusingModbus())
                with patch.object(plugin, "log"):
                    getattr(p, name)(_action(**props))
                self.assertFalse(p.store["export_active"])
                self.assertEqual(_fired(p, "exportStarted"), [])

    def test_a_started_export_has_a_stop_to_pair_with(self):
        """Started by a force action, ended by Set Self-Consumption: one of each."""
        p = _action_plugin(FS._FakeModbus())
        with patch.object(plugin, "log"):
            p.actionForceExport(_action(powerKw="5"))
            p.actionSetSelfConsumption(_action())
        self.assertEqual(len(_fired(p, "exportStarted")), 1)
        self.assertEqual(len(_fired(p, "exportStopped")), 1)


class TestTheOtherTwoPlacesAnExportIsStopped(unittest.TestCase):

    def _cheap_window_start(self, exporting, takes=True):
        p = CW._mk(soc=40.8)
        p.modbus.force_charge.return_value = takes
        p.store["export_active"] = exporting
        with patch.object(plugin, "log"), \
                patch.object(p, "_in_flux_cheap_window", return_value=True):
            p._act_on_decision(CW._decision(50.0))
        return p

    def test_a_cheap_window_charge_that_takes_over_from_an_export(self):
        for exporting in (True, False):
            with self.subTest(exporting=exporting):
                p = self._cheap_window_start(exporting)
                self.assertTrue(p.store["cheap_window_import_active"])
                self.assertFalse(p.store["export_active"])
                self.assertEqual(len(_fired(p, "exportStopped")), 1 if exporting else 0)

    def test_a_cheap_window_charge_that_does_not_start_stops_nothing(self):
        p = self._cheap_window_start(True, takes=False)
        self.assertFalse(p.store["cheap_window_import_active"])
        self.assertTrue(p.store["export_active"])
        self.assertEqual(_fired(p, "exportStopped"), [])

    def test_holding_a_cheap_window_charge_fires_nothing_more(self):
        p = self._cheap_window_start(True)
        with patch.object(plugin, "log"), \
                patch.object(p, "_in_flux_cheap_window", return_value=True):
            p._act_on_decision(CW._decision(50.0))
        self.assertEqual(len(_fired(p, "exportStopped")), 1)

    def _restart_after_a_window(self, exporting):
        p = R11._mk()
        p.modbus = R11._modbus()
        p._trigger_event = MagicMock()
        ended = datetime.now(UTC) - timedelta(minutes=30)
        p.store.update({"vpp_state": plugin.VPP_ACTIVE, "vpp_active": True,
                        "export_active": exporting, "vpp_cutoff_raised": True,
                        "vpp_event": {"start_time": ended - timedelta(hours=1),
                                      "end_time": ended, "duration_hrs": 1.0}})
        with patch.object(plugin, "log"), patch.object(plugin, "vpp_log"):
            p._rehydrate_vpp_state()
        return p

    def test_a_restart_after_an_axle_window_ended_stops_its_export(self):
        for exporting in (True, False):
            with self.subTest(exporting=exporting):
                p = self._restart_after_a_window(exporting)
                self.assertEqual(p.store["vpp_state"], plugin.VPP_IDLE)
                self.assertFalse(p.store["export_active"])
                p.modbus.set_self_consumption.assert_called_once()
                self.assertEqual(len(_fired(p, "exportStopped")), 1 if exporting else 0)


# ================================================================
# Audit of batch D, lesser points - a force action that fails part way
# ================================================================

class _HalfRefusingModbus(_RefusingModbus):
    """Refuses the three force commands and takes Self Consumption."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.self_consumption_asked = 0

    def set_self_consumption(self):
        self.self_consumption_asked += 1
        return True


class TestAForceActionThatFailsPartWay(unittest.TestCase):
    """night_export, daytime_export and force_charge are each several writes. A
    False from one of them does not say which write failed: Remote EMS may be on,
    a mode may be set, a limit may be pinned. "Nothing was changed" was a guess."""

    def _run(self, name, props, modbus, **store):
        p = _action_plugin(modbus, **store)
        p.store.setdefault("vpp_state", plugin.VPP_IDLE)
        with patch.object(plugin, "log") as logged:
            getattr(p, name)(_action(**props))
        (line,) = _lines(logged, "did not take effect", level="WARNING")
        _is_plain(self, line)
        return p, line

    def test_it_does_not_claim_that_nothing_was_changed(self):
        for name, _said, props in FORCE_ACTIONS:
            with self.subTest(action=name):
                _p, line = self._run(name, props, _HalfRefusingModbus())
                self.assertNotIn("Nothing was changed", line)
                self.assertIn("some of them may have reached the inverter", line)

    def test_with_nothing_else_running_self_consumption_is_written_and_confirmed(self):
        for name, _said, props in FORCE_ACTIONS:
            with self.subTest(action=name):
                modbus = _HalfRefusingModbus()
                p, line = self._run(name, props, modbus)
                self.assertEqual(modbus.self_consumption_asked, 1)
                self.assertFalse(p.store.get("vpp_handback_pending"))
                self.assertIn("Self Consumption was written again and the inverter "
                              "confirmed it", line)

    def test_a_hand_back_that_is_not_confirmed_is_asked_again_every_tick(self):
        for name, _said, props in FORCE_ACTIONS:
            with self.subTest(action=name):
                p, line = self._run(name, props, _RefusingModbus())
                self.assertTrue(p.store["vpp_handback_pending"])
                self.assertIn("did not confirm that either", line)
                self.assertIn("asked again on every tick", line)

    def test_what_was_already_running_is_left_to_its_own_checks(self):
        """A failed Force Daytime Export while a night export runs: the export is
        still the plugin's, and writing Self Consumption would stop it."""
        for flag in ("export_active", "import_active"):
            with self.subTest(running=flag):
                modbus = _HalfRefusingModbus()
                p, line = self._run("actionForceDaytimeExport", {}, modbus, **{flag: True})
                self.assertEqual(modbus.self_consumption_asked, 0)
                self.assertTrue(p.store[flag])
                self.assertFalse(p.store.get("vpp_handback_pending"))
                self.assertIn("What was running before is still the plugin's to drive", line)

    def test_with_no_connection_it_says_nothing_was_sent(self):
        for name, _said, props in FORCE_ACTIONS:
            with self.subTest(action=name):
                p, line = self._run(name, props, None)
                self.assertIn("no connection to the inverter", line)
                self.assertIn("Nothing was sent", line)
                self.assertFalse(p.store.get("vpp_handback_pending"))


if __name__ == "__main__":
    unittest.main()
