#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_review_2026_12_06_followup.py
# Description: Pins batches H and I of the 06-12-2026 deep review and the two points
#              the audit of batch I left (the TestAuditD1 and TestAuditD2 classes at
#              the end): the points the audits of batches E and F left for a
#              follow-up, and what came of them. Each class names its point.
#              No network anywhere: every reply is a stub, and every meter, account,
#              site and event id is made up.
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.0

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))

import test_plugin_daily_energy as DE          # noqa: E402  (the repo's own plugin factory; it stubs indigo)
import test_review_2026_12_06_money as M       # noqa: E402  (batch E's stubs and fixtures)
import plugin                                  # noqa: E402
import axle_account as AA                      # noqa: E402
import axle_email as AE                        # noqa: E402
import free_hour_credits as fh                 # noqa: E402
import octopus_api                             # noqa: E402
import _tmpdirs                                # noqa: E402


# ============================================================
# Point 2 (finding 51): a token that claims to live longer than Axle's do
# ============================================================

class TestPoint2ATokenThatClaimsToLiveAMonth(unittest.TestCase):
    """Axle's tokens live seven days. One whose expiry is 30 days off was not minted
    by Axle for this, and it must be refused where it is READ as well as where it is
    chosen: the two bounds are separate, and the suite stayed green with the first
    one taken out."""

    NOW   = M._AA_NOW
    MONTH = NOW + timedelta(days=30)

    def test_the_expiry_reader_refuses_it(self):
        self.assertIsNone(AA._expiry(self.MONTH.timestamp(), self.NOW.timestamp()))

    def test_the_expiry_reader_still_takes_a_real_seven_day_token(self):
        week = self.NOW + timedelta(days=7)
        self.assertEqual(AA._expiry(week.timestamp(), self.NOW.timestamp()), week)

    def test_the_mailbox_walk_does_not_hand_it_on(self):
        token = M._jwt(int(self.MONTH.timestamp()))
        with tempfile.TemporaryDirectory() as td:
            g = M._mail_store(td, m=M._token_mail(token))
            self.assertEqual(list(AA.iter_mail_tokens(root_glob=g, now=self.NOW.timestamp())), [])

    def test_the_walk_still_hands_on_the_real_token_beside_it(self):
        month = M._jwt(int(self.MONTH.timestamp()))
        good  = M._jwt(int((self.NOW + timedelta(days=5)).timestamp()))
        with tempfile.TemporaryDirectory() as td:
            g = M._mail_store(td, a_month=M._token_mail(month), b_good=M._token_mail(good))
            found = list(AA.iter_mail_tokens(root_glob=g, now=self.NOW.timestamp()))
        self.assertEqual([t[0] for t in found], [good])

    def test_the_chooser_refuses_it_however_it_arrived(self):
        walk = [(M._jwt(int(self.MONTH.timestamp())), self.MONTH, "site-abc")]
        self.assertIsNone(AA.newest_live_token(now=self.NOW.timestamp(), iterator=walk))


# ============================================================
# Point 3 (finding 58): a fault on the way is not Octopus saying no
# ============================================================

def _uncoded_error(message):
    """An `errors` entry with no Octopus error code. Batch I: it is an answer all
    the same, read on its words, and counted when they say nothing known."""
    return {"data": None, "errors": [{"message": message}]}


class _Dropped(Exception):
    """Stands in for requests.RequestException: the suite runs with `requests` stubbed."""


class TestPoint3AFaultOnTheWayIsNotARefusal(unittest.TestCase):
    """Only a reply Octopus wrote may be read for refusal words. "Connection
    closed" has "closed" in it: from the transport it gave a Sunday's free hour up
    at first sight. Batch I (audit of batch H) moved the line: an `errors` entry
    with no code IS a reply, read on its words. See
    TestBatchIH1WhoWroteTheErrorDecidesHowItIsRead, and for words that are a
    refusal's and a fault's together TestAuditD1WordsOfBothKindsAreCountedNotBelieved."""

    def setUp(self):
        self.api = M._octo()
        self._orig = octopus_api.requests
        octopus_api.requests = MagicMock()
        octopus_api.requests.RequestException = _Dropped
        self.addCleanup(setattr, octopus_api, "requests", self._orig)

    def _book(self, payload, code="EVENT_1"):
        octopus_api.requests.post.side_effect = None
        octopus_api.requests.post.return_value = M._OctoResp(payload)
        return self.api.book_happy_hour_event(code)

    def _book_raising(self, exc, code="EVENT_1"):
        octopus_api.requests.post.side_effect = exc
        return self.api.book_happy_hour_event(code)

    def _book_http(self, status, code="EVENT_1"):
        octopus_api.requests.post.side_effect = None
        octopus_api.requests.post.return_value = M._OctoResp({}, ok=False, status=status)
        return self.api.book_happy_hour_event(code)

    def test_what_the_transport_says_is_never_read_for_refusal_words(self):
        """Edited in batch I. It used to feed these words in as `errors` entries
        with no code; those are answers now, read on their words. The same words
        from the transport itself are still never a refusal, however often."""
        for words in ("upstream connect error: connection closed before headers",
                      "Connection closed.",
                      "The request ended before a reply was read.",
                      "Could not reach any other service.",
                      "Service not found."):
            with self.subTest(words=words):
                for attempt in range(1, 6):
                    got = self._book_raising(_Dropped(words), "E-" + words)
                    self.assertFalse(got["ok"])
                    self.assertFalse(got["permanent"],
                                     f"a passing fault gave the slot up on try {attempt}")

    def test_a_coded_error_that_only_reports_a_fault_on_the_way_is_never_a_refusal(self):
        """Edited in batch I: the words here no longer carry "closed", "ended" or
        "other". A coded error with one of those in it beside a fault's words is
        counted (audit of batch I), so it is not "never a refusal" and is pinned
        in TestAuditD1WordsOfBothKindsAreCountedNotBelieved."""
        for words in ("Internal server error: connection reset by a service upstream.",
                      "Gateway timeout. The request timed out.",
                      "Service temporarily unavailable, the connection was reset."):
            with self.subTest(words=words):
                for attempt in range(1, 6):
                    got = self._book(M._book_reply("KT-CT-9999", words), "E-" + words)
                    self.assertFalse(got["permanent"],
                                     f"a passing fault gave the slot up on try {attempt}")

    def test_a_dropped_connection_or_a_server_fault_does_not_count_towards_giving_up(self):
        unknown = M._book_reply("OE-9999", "Something we have not seen.")
        self.assertFalse(self._book(unknown)["permanent"])
        self.assertFalse(self._book(unknown)["permanent"])
        for _ in range(4):
            self.assertFalse(self._book_raising(
                _Dropped("Connection closed by the other end"))["permanent"])
            self.assertFalse(self._book_http(503)["permanent"])
        third = self._book(unknown)
        self.assertTrue(third["permanent"], "the third answer Octopus wrote is still the limit")
        self.assertIn("3 times running", third["reason"])

    def test_the_reason_says_when_the_error_carried_no_code(self):
        """Edited in batch I: an error with no code is an answer, so the reason
        names it as one with no code, refusal or not."""
        for words in ("Event is full", "Something went wrong."):
            got = self._book(_uncoded_error(words), "E-" + words)
            self.assertIn("no error code", got["reason"])
            self.assertIn(words, got["reason"])

    def test_a_refusal_octopus_wrote_is_still_permanent_at_once(self):
        for code, words in (("OE-1305", "The Saving Sessions event could not be found."),
                            ("OE-1308", "Account ineligible."),
                            ("OE-7777", "This event is full."),
                            ("OE-7777", "This event has closed."),
                            ("OE-7777", "The event has ended."),
                            ("OE-7777", "You have already booked the maximum number of slots."),
                            ("OE-7777", "You cannot book any other slot this weekend.")):
            with self.subTest(code=code, words=words):
                self.assertTrue(
                    self._book(M._book_reply(code, words), code + words)["permanent"])


# ============================================================
# Point 4 (finding 53): one window this plugin drove, plus an event only Axle list
# ============================================================

_LOCAL_EVENING = ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00", 3.997)
_AXLE_ONLY     = ("2026-08-16T16:00:00+00:00", "2026-08-16T17:00:00+00:00", None)


class TestPoint4OneWindowOfOursAndOneOnlyAxleList(unittest.TestCase):
    """The mail names a date and a kWh figure, never the event's clock times. A date
    with a window this plugin drove and an event it holds no figure for used to be
    refused outright. A candidate FITS when the plugin's own figure for it is within
    WINDOW_KWH_MARGIN of the mail's: exactly one that fits is taken, and a refusal
    says whether none fitted or more than one did."""

    def _parse(self, kwh, windows):
        return AE.parse_settlement_email(M._MAIL_SENDER, M._MAIL_SUBJECT, M._mail_body(kwh),
                                         M._MAIL_AT, window_lookup=lambda d: windows)

    def test_the_mail_whose_figure_fits_our_window_is_keyed_to_it(self):
        for order in ([_AXLE_ONLY, _LOCAL_EVENING], [_LOCAL_EVENING, _AXLE_ONLY]):
            with self.subTest(first=order[0][0]):
                got = self._parse(3.87, order)
                self.assertEqual(got["note"], "")
                self.assertEqual(got["payload"]["transactions"][0]["start_time"],
                                 "2026-08-16T19:00:00+00:00")
                self.assertEqual(got["payload"]["transactions"][0]["credit_pence"], 387)

    def test_a_figure_that_fits_nothing_we_hold_is_refused_and_the_note_says_why(self):
        got = self._parse(1.25, [_AXLE_ONLY, _LOCAL_EVENING])
        self.assertIsNone(got["payload"])
        self.assertIsNone(got["window"])
        self.assertIn("2 events", got["note"])
        self.assertIn("2026-08-16T16:00 and 2026-08-16T19:00", got["note"])
        self.assertIn("no figure of its own for the one starting 2026-08-16T16:00", got["note"])
        self.assertIn("not within 0.5 kWh", got["note"])

    def test_a_figure_that_fits_two_of_ours_is_refused_and_the_note_says_so(self):
        three = [_AXLE_ONLY, _LOCAL_EVENING,
                 ("2026-08-16T21:00:00+00:00", "2026-08-16T22:00:00+00:00", 3.7)]
        got = self._parse(3.87, three)
        self.assertIsNone(got["payload"])
        self.assertIn("3 events", got["note"])
        self.assertIn("within 0.5 kWh of this plugin's own figure for more than one", got["note"])
        self.assertIn("2026-08-16T19:00 and 2026-08-16T21:00", got["note"])

    def test_with_no_figure_of_our_own_for_any_of_them_nothing_is_taken(self):
        blind = [_AXLE_ONLY, ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00", None)]
        got = self._parse(3.87, blind)
        self.assertIsNone(got["payload"])
        self.assertIn("no figure of its own for any of them", got["note"])

    def test_a_figure_that_is_not_a_number_is_not_a_figure(self):
        for bad in (True, "3.9", float("nan")):
            with self.subTest(bad=repr(bad)):
                odd = [_AXLE_ONLY, ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00", bad)]
                self.assertIsNone(self._parse(3.87, odd)["payload"])

    def test_two_windows_we_both_hold_are_told_apart_as_before(self):
        self.assertEqual(self._parse(3.87, M._TWO_WINDOWS)["payload"]["transactions"][0]["start_time"],
                         "2026-08-16T19:00:00+00:00")
        # ...including a figure further from ours than the margin, when it is
        # still plainly nearer one window than the other.
        self.assertEqual(self._parse(5.0, M._TWO_WINDOWS)["payload"]["transactions"][0]["start_time"],
                         "2026-08-16T19:00:00+00:00")
        close = [("2026-08-16T16:00:00+00:00", "2026-08-16T17:00:00+00:00", 3.7), _LOCAL_EVENING]
        got = self._parse(3.87, close)
        self.assertIsNone(got["payload"])
        self.assertIn("does not say which one it is for", got["note"])

    def _plugin(self, td):
        path = os.path.join(td, "vpp_ledger.json")
        start, end, kwh = _LOCAL_EVENING
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1,
                       "axle": {"events": [{"start_time": _AXLE_ONLY[0], "end_time": _AXLE_ONLY[1],
                                            "opted_out_at": None, "settled_via": None}]},
                       "local": [{"start_time": start, "end_time": end, "export_kwh": kwh + 0.3,
                                  "window_kwh": kwh, "rate_per_kwh": 1.0, "estimate_gbp": kwh,
                                  "driver": "self"}]}, fh)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {"axleEnabled": True, "ledgerStaleDays": "7"}
        p.store       = {"vpp_ledger_stale": "", "vpp_ledger_logged": 0.0}
        p._vpp_ledger_path   = MagicMock(return_value=path)
        p._vpp_ledger_cache  = None
        p._update_vpp_device = MagicMock()
        return p, path

    def test_the_plugin_files_the_mail_for_the_window_it_drove(self):
        with tempfile.TemporaryDirectory() as td:
            p, path = self._plugin(td)
            self.assertEqual(sorted(p._window_for_event_date(date(2026, 8, 16))),
                             sorted([_AXLE_ONLY, _LOCAL_EVENING], key=lambda c: c[0]))
            with patch.object(plugin, "vpp_log") as said:
                p._ingest_settlement_email(M._MAIL_SENDER, M._MAIL_SUBJECT,
                                           M._mail_body(3.87), M._MAIL_AT)
            with open(path, encoding="utf-8") as fh:
                rows = json.load(fh)["axle"]["transactions"]
            self.assertEqual([(r["start_time"], r["credit_pence"]) for r in rows],
                             [("2026-08-16T19:00:00+00:00", 387)])
            self.assertIn("imported", M._logged(said))

    def test_the_plugins_log_line_for_a_refusal_carries_the_reason(self):
        with tempfile.TemporaryDirectory() as td:
            p, _path = self._plugin(td)
            with patch.object(plugin, "vpp_log") as said:
                p._ingest_settlement_email(M._MAIL_SENDER, M._MAIL_SUBJECT,
                                           M._mail_body(1.25), M._MAIL_AT)
            line = M._logged(said)
            self.assertIn("not imported", line)
            self.assertIn("no figure of its own for the one starting", line)


# ============================================================
# Point 5 (finding 50): the advice when Axle move the account to another site
# ============================================================

class TestPoint5TheAdviceForAnotherSite(unittest.TestCase):
    """The log said to remove the saved site and restart. A running plugin writes
    the site it holds back to the file when it stops, so that undid itself. The
    plugin does not forget the site by itself (a mail that looks like Axle's would
    then move the ledger to another account), so the wording has to be right."""

    def _p(self, folder=None):
        p = DE._mk(folder or _tmpdirs.mkdtemp())
        p.pluginPrefs.update({"axleReadAccount": True, "axleEnabled": True})
        p._merge_axle_payload    = MagicMock(return_value=0)
        p._check_unsettled_money = MagicMock()
        return p

    def _run(self, p, walk):
        events  = MagicMock(return_value={"events": [], "note": ""})
        account = MagicMock(return_value={"payload": None, "note": "not tried"})
        now     = datetime.now(timezone.utc)
        tokens  = [(M._jwt(int((now + timedelta(days=d)).timestamp()), s),
                    now + timedelta(days=d), s) for d, s in walk]
        with patch.object(plugin._axle_account, "iter_mail_tokens",
                          return_value=tokens) as walked, \
             patch.object(plugin._axle_account, "fetch_events", events), \
             patch.object(plugin._axle_account, "fetch_account", account), \
             patch.object(plugin, "vpp_log") as said:
            p._poll_axle_account()
        return events, M._logged(said), walked

    def test_a_mismatch_walks_the_mailbox_once(self):
        p = self._p()
        p.store["axle_site_id"] = "site-abc"
        events, _said, walked = self._run(p, [(6, "someone-else")])
        events.assert_not_called()
        self.assertEqual(walked.call_count, 1)

    def test_an_ordinary_read_walks_it_once_too(self):
        p = self._p()
        p.store["axle_site_id"] = "site-abc"
        events, _said, walked = self._run(p, [(3, "site-abc")])
        self.assertEqual(events.call_args[0][0], "site-abc")
        self.assertEqual(walked.call_count, 1)

    def test_the_advice_says_to_stop_the_plugin_before_the_file_is_changed(self):
        p = self._p()
        p.store["axle_site_id"] = "site-abc"
        _events, said, _walked = self._run(p, [(6, "someone-else")])
        self.assertIn("different site", said)
        self.assertIn("accumulators.json", said)
        self.assertLess(said.index("stop the plugin"), said.index("accumulators.json"))
        self.assertLess(said.index("accumulators.json"), said.index("start the plugin again"))
        self.assertIn("while the plugin runs does nothing", said)

    def test_the_plugin_does_not_move_to_the_other_site_by_itself(self):
        p = self._p()
        p.store["axle_site_id"] = "site-abc"
        for _ in range(3):
            events, _said, _walked = self._run(p, [(6, "someone-else")])
            events.assert_not_called()
        self.assertEqual(p.store["axle_site_id"], "site-abc")

    def test_what_the_old_advice_did_a_stop_writes_the_held_site_back(self):
        p = self._p()
        p.store["axle_site_id"] = "site-abc"
        path = os.path.join(p.data_dir, "accumulators.json")
        plugin.Plugin._save_accumulators_locked(p, path)
        with open(path, encoding="utf-8") as fh:
            saved = json.load(fh)
        saved.pop("axle_site_id")                      # the entry "removed" while it runs
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(saved, fh)
        plugin.Plugin._save_accumulators_locked(p, path)   # ...and the plugin stops
        q = self._p(p.data_dir)
        q._load_accumulators()
        self.assertEqual(q.store.get("axle_site_id"), "site-abc")

    def test_the_steps_in_the_advice_do_let_the_new_site_be_read(self):
        p = self._p()
        p.store["axle_site_id"] = "site-abc"
        path = os.path.join(p.data_dir, "accumulators.json")
        plugin.Plugin._save_accumulators_locked(p, path)   # the plugin stops
        with open(path, encoding="utf-8") as fh:
            saved = json.load(fh)
        saved["axle_site_id"] = ""                         # the file is changed
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(saved, fh)
        q = self._p(p.data_dir)                            # ...and it starts again
        q._load_accumulators()
        self.assertFalse(q.store.get("axle_site_id"))
        events, _said, _walked = self._run(q, [(6, "new-site")])
        self.assertEqual(events.call_args[0][0], "new-site")
        self.assertEqual(q.store.get("axle_site_id"), "new-site")


# ============================================================
# Point 6: a running window that Axle mark as opted out
# ============================================================

class TestPoint6ARunningWindowMarkedOptedOut(unittest.TestCase):
    """An opted-out event reads as "no event", and a window that is already
    running rides out an empty poll to its stored end: the right thing for a blip,
    and the wrong thing here, because Axle do not pay for an opted-out event. The
    battery was sold to the grid for nothing until the window's own clock ran out."""

    START = datetime(2026, 11, 3, 17, 0, tzinfo=timezone.utc)
    END   = datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc)
    NOW   = datetime(2026, 11, 3, 17, 20, tzinfo=timezone.utc)

    def _running(self, opted_out, reply=None, last_error=None):
        stored = M._event(self.START, self.END)
        p = M._vpp_plugin(_tmpdirs.mkdtemp(), plugin.VPP_ACTIVE, stored)
        for name in ("_flux_window_ended", "_vpp_transition"):
            setattr(p, name, MagicMock())
        p._vpp_flux_carries = MagicMock(return_value=False)
        p._vpp_event_log_path = MagicMock(return_value=os.path.join(p.data_dir, "event.jsonl"))
        p.modbus.connected = True
        p.modbus.set_self_consumption.return_value = True
        p.axle.get_next_event.return_value = reply
        p.axle.last_error      = last_error
        p.axle.last_opted_out  = opted_out
        return p, stored

    def _poll(self, p, now=None):
        with M._Frozen(now or self.NOW), patch.object(plugin, "vpp_log") as said:
            p._poll_vpp()
        return M._logged(said)

    def test_the_next_poll_hands_the_inverter_back(self):
        p, _stored = self._running((self.START, self.END))
        said = self._poll(p)
        p.modbus.set_self_consumption.assert_called_once()
        p._restore_discharge_cutoff.assert_called_once()
        p._flux_window_ended.assert_called_once()
        self.assertFalse(p.store["vpp_active"])
        self.assertFalse(p.store["export_active"])
        self.assertIsNone(p.store["vpp_event"])
        self.assertFalse(p.store["vpp_handback_pending"])
        self.assertIn("opted out", said)

    def test_it_is_said_in_one_line_that_gives_the_time_left(self):
        p, _stored = self._running((self.START, self.END))
        said = self._poll(p)
        lines = [line for line in said.split(" | ") if "opted out" in line]
        self.assertEqual(len(lines), 1, said)
        self.assertIn("40 minutes before", lines[0])
        self.assertIn("(5pm to 6pm)", lines[0])
        self.assertIn("do not pay", lines[0])
        self.assertTrue(lines[0].isascii())

    def test_a_hand_back_that_does_not_land_is_kept_pending_as_at_a_normal_end(self):
        p, _stored = self._running((self.START, self.END))
        p.modbus.set_self_consumption.return_value = False
        said = self._poll(p)
        self.assertTrue(p.store["vpp_handback_pending"])
        self.assertIn("NOT confirmed", said)

    def test_a_poll_that_only_came_back_empty_still_rides_to_the_stored_end(self):
        for last_error in (None, "HTTP 503"):
            with self.subTest(last_error=last_error):
                p, stored = self._running(None, last_error=last_error)
                self._poll(p)
                p.modbus.set_self_consumption.assert_not_called()
                self.assertTrue(p.store["vpp_active"])
                self.assertIs(p.store["vpp_event"], stored)

    def test_only_a_plain_true_from_axle_counts(self):
        """The client hands on (start, end) only for `opted_out: true`. Anything it
        could not have written, a MagicMock client included, changes nothing."""
        for odd in (True, "true", 1, (self.START,), (None, None), ("17:00", "18:00"),
                    MagicMock()):
            with self.subTest(odd=repr(odd)[:30]):
                p, stored = self._running(odd)
                self._poll(p)
                p.modbus.set_self_consumption.assert_not_called()
                self.assertIs(p.store["vpp_event"], stored)

    def test_an_opted_out_event_that_is_not_the_one_running_changes_nothing(self):
        later = (self.END + timedelta(hours=2), self.END + timedelta(hours=3))
        p, stored = self._running(later)
        self._poll(p)
        p.modbus.set_self_consumption.assert_not_called()
        self.assertIs(p.store["vpp_event"], stored)

    def test_the_client_says_which_event_was_opted_out_and_forgets_it_on_the_next_poll(self):
        import axle_api
        api = axle_api.AxleAPI("token123", logger=MagicMock())
        self.assertIsNone(api.last_opted_out)
        reply = dict(M.TestFinding52AnOptedOutEvent.REPLY, opted_out=True)
        resp  = MagicMock(status_code=200, content=b'{"x":1}', text='{"x":1}')
        resp.json.return_value = reply
        with patch.object(axle_api.requests, "get", MagicMock(return_value=resp)):
            self.assertIsNone(api.get_next_event())
            self.assertEqual(api.last_opted_out,
                             (datetime(2026, 3, 20, 18, 0, tzinfo=timezone.utc),
                              datetime(2026, 3, 20, 19, 30, tzinfo=timezone.utc)))
            for value in (False, None, "2026-03-20T09:00:00+00:00", 1):
                resp.json.return_value = dict(reply, opted_out=value)
                api.get_next_event()
                self.assertIsNone(api.last_opted_out, repr(value))


# ============================================================
# Point 7: a credit left for good is named once, however long the list grows
# ============================================================

class TestPoint7ALeftCreditIsNotNamedAgain(unittest.TestCase):
    """The list of credits left for good keeps its newest 100 keys. One that rolled
    out while Octopus still listed it looked new on the next run, so it was left and
    logged a second time."""

    POSTED = datetime(2026, 10, 5, tzinfo=timezone.utc)

    @staticmethod
    def _credit(n):
        return {"id": f"s{n}", "posted": "2026-10-05", "amount_p": 100 + n,
                "title": "Saving Session reward", "reason": "SAVING_SESSION_REWARD",
                "reversed": False}

    def _run(self, led, credits):
        left = []
        fh.assign_credits(led, credits, now=self.POSTED + timedelta(days=15), left=left)
        return left

    def test_one_that_octopus_still_lists_is_not_left_a_second_time(self):
        led   = fh.new_ledger()
        first = self._credit(0)
        self.assertEqual(self._run(led, [first]), [first])
        listed = [first]
        for n in range(1, fh.LEFT_KEYS_KEPT + 30):
            listed.append(self._credit(n))
            again = [c for c in self._run(led, listed) if c is first]
            self.assertEqual(again, [], f"named again once {n} more had been left")
        self.assertEqual(self._run(led, listed), [])

    def test_the_list_still_shrinks_once_octopus_stops_listing_them(self):
        led    = fh.new_ledger()
        listed = [self._credit(n) for n in range(fh.LEFT_KEYS_KEPT + 30)]
        self._run(led, listed)
        self.assertEqual(len(led["left_credit_keys"]), fh.LEFT_KEYS_KEPT + 30)
        self._run(led, [])
        self.assertEqual(len(led["left_credit_keys"]), fh.LEFT_KEYS_KEPT)

    def test_a_key_still_listed_is_the_last_to_go(self):
        led    = fh.new_ledger()
        listed = [self._credit(n) for n in range(fh.LEFT_KEYS_KEPT + 30)]
        self._run(led, listed)
        oldest = listed[0]
        self._run(led, [oldest])
        self.assertIn(fh.credit_key(oldest), led["left_credit_keys"])
        self.assertEqual(self._run(led, [oldest]), [])


# ============================================================
# Point 8: the export comparison is answered from memory on a web request
# ============================================================

class _ExportMeter:
    """Stands in for the Octopus client: records which thread asked, and can be
    held at a gate so a test can look while a refresh is still running."""

    api_key = "k"

    def __init__(self):
        self.threads = []
        self.gate    = None

    def get_export_kwh_for_date(self, date_str, mpan, serial):
        self.threads.append(threading.get_ident())
        if self.gate is not None:
            self.gate.wait(3)
        return {"kwh": 1.0, "slots": 48}


class TestPoint8TheExportComparisonIsAnsweredFromMemory(unittest.TestCase):
    """/api/export-sync is answered on the web server's own thread. Its cache
    lasts six hours and is filled once a day, so for most of the day the first
    request asked Octopus for a week of readings, one day at a time, before it
    answered: up to seven 15 second timeouts on a thread the dashboard waits for."""

    def _p(self, cached_age_s=None):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.octopus       = _ExportMeter()
        p.export_mpan   = "2000000000002"
        p.export_serial = "00E0"
        if cached_age_s is not None:
            p.store["export_sync_cache"] = {
                "_cached_at": time.time() - cached_age_s,
                "data": {"available": True, "reason": "", "rows": [{"date": "old"}],
                         "summary": {"days_compared": 1}, "computed_at": "earlier"}}
        return p

    def _wait(self, p):
        worker = getattr(p, "_export_sync_worker", None)
        self.assertIsNotNone(worker, "nothing was started to refresh the figure")
        worker.join(10)
        self.assertFalse(worker.is_alive())

    def test_an_expired_cache_is_served_as_it_is_and_refreshed_elsewhere(self):
        p   = self._p(cached_age_s=7 * 3600)
        me  = threading.get_ident()
        got = p.get_dashboard_export_sync()
        self.assertNotIn(me, p.octopus.threads, "the web thread went to Octopus")
        self.assertEqual(got["rows"], [{"date": "old"}])
        self.assertTrue(got["available"])
        self.assertTrue(got["refreshing"])
        self._wait(p)
        self.assertEqual(len(p.octopus.threads), plugin.Plugin.EXPORT_SYNC_WINDOW_DAYS)
        self.assertNotIn(me, p.octopus.threads)
        fresh = p.get_dashboard_export_sync()
        self.assertEqual(len(fresh["rows"]), plugin.Plugin.EXPORT_SYNC_WINDOW_DAYS)
        self.assertNotIn("refreshing", fresh)

    def test_the_answer_held_in_the_cache_is_not_itself_marked(self):
        p = self._p(cached_age_s=7 * 3600)
        p.octopus.gate = threading.Event()
        try:
            p.get_dashboard_export_sync()
            self.assertNotIn("refreshing", p.store["export_sync_cache"]["data"])
        finally:
            p.octopus.gate.set()
            self._wait(p)

    def test_with_nothing_held_yet_it_says_so_and_does_not_fetch(self):
        p   = self._p()
        me  = threading.get_ident()
        got = p.get_dashboard_export_sync()
        self.assertNotIn(me, p.octopus.threads)
        self.assertFalse(got["available"])
        self.assertTrue(got["refreshing"])
        self.assertIn("being worked out", got["reason"])
        self.assertEqual(got["rows"], [])
        self._wait(p)
        self.assertTrue(p.get_dashboard_export_sync()["available"])

    def test_a_fresh_cache_is_served_and_nothing_is_started(self):
        p   = self._p(cached_age_s=60)
        got = p.get_dashboard_export_sync()
        self.assertEqual(got["rows"], [{"date": "old"}])
        self.assertNotIn("refreshing", got)
        self.assertIsNone(getattr(p, "_export_sync_worker", None))
        self.assertEqual(p.octopus.threads, [])

    def test_requests_while_a_refresh_runs_do_not_start_a_second_one(self):
        p = self._p(cached_age_s=7 * 3600)
        p.octopus.gate = threading.Event()
        try:
            p.get_dashboard_export_sync()
            first = p._export_sync_worker
            for _ in range(5):
                self.assertTrue(p.get_dashboard_export_sync()["refreshing"])
            self.assertIs(p._export_sync_worker, first)
        finally:
            p.octopus.gate.set()
            self._wait(p)
        self.assertEqual(len(p.octopus.threads), plugin.Plugin.EXPORT_SYNC_WINDOW_DAYS)

    def test_a_refresh_that_keeps_failing_is_not_started_on_every_request(self):
        p = self._p()
        p.octopus.get_export_kwh_for_date = MagicMock(side_effect=RuntimeError("down"))
        with patch.object(plugin, "_london_now", side_effect=RuntimeError("no clock")):
            p.get_dashboard_export_sync()
            self._wait(p)
            first = p._export_sync_worker
            for _ in range(5):
                got = p.get_dashboard_export_sync()
                self.assertFalse(got["available"])
            self.assertIs(p._export_sync_worker, first)

    def test_without_an_export_meter_the_answer_is_what_it_always_was(self):
        p = self._p()
        p.export_mpan = ""
        got = p.get_dashboard_export_sync()
        self.assertFalse(got["available"])
        self.assertIn("Export MPAN", got["reason"])
        self.assertNotIn("refreshing", got)
        self.assertIsNone(getattr(p, "_export_sync_worker", None))

    def test_the_plugins_own_daily_run_still_fetches_where_it_is(self):
        p  = self._p(cached_age_s=7 * 3600)
        me = threading.get_ident()
        got = p._compute_export_sync(force=True)
        self.assertEqual(p.octopus.threads, [me] * plugin.Plugin.EXPORT_SYNC_WINDOW_DAYS)
        self.assertNotIn("refreshing", got)

    def test_the_web_thread_is_left_as_it_was_found(self):
        p = self._p(cached_age_s=7 * 3600)
        self.assertFalse(octopus_api.is_memory_only())
        p.get_dashboard_export_sync()
        self.assertFalse(octopus_api.is_memory_only())
        self._wait(p)



# ============================================================
# Point 1 (audit of batch E, E1): a banded day that has no import price
# ============================================================

import sqlite3                                 # noqa: E402
import economics                               # noqa: E402

_P1_DAY   = M._hist_day(2)                     # 4 December 2026, a GMT day
_P1_START = datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc)


def _unpriced(offset, **extra):
    """A history row for a banded day recorded with no import price."""
    return M._hist_row(offset, rate_today_p=None, import_rate_basis="estimated", **extra)


def _p1_econ(rows):
    folder = _tmpdirs.mkdtemp()
    M._write_hist(folder, rows)
    E = economics.Economics(folder, octopus=M._LedgerOnTheCheapBand(),
                            now_fn=lambda: M._SETTLE_NOW)
    E.logger = MagicMock()
    return E


class TestPoint1TheTotalsKeepWhatIsKnown(unittest.TestCase):
    """The day's export income and standing charge are known whatever its import
    price is. The totals used to drop the whole day."""

    def _week(self, rows):
        return _p1_econ(rows)._period_economics_summary(15.0, 13.0)["week"]

    def test_the_export_income_of_the_unpriced_day_is_in_the_week(self):
        week = self._week([M._hist_row(3, home_kwh=20.0), _unpriced(2, home_kwh=20.0)])
        self.assertEqual(week["export_total_gbp"], 0.9, "3 kWh at 15p on each of two days")
        self.assertEqual(week["export_kwh"], 6.0)

    def test_its_standing_charge_is_in_the_bill_and_in_the_grid_only_figure(self):
        both = self._week([M._hist_row(3, home_kwh=20.0), _unpriced(2, home_kwh=20.0)])
        one  = self._week([M._hist_row(3, home_kwh=20.0)])
        self.assertAlmostEqual(both["elec_whole_house_total_gbp"] - one["elec_whole_house_total_gbp"],
                               0.615, delta=0.006)
        self.assertAlmostEqual(both["no_solar_total_gbp"] - one["no_solar_total_gbp"],
                               0.615, delta=0.006)
        self.assertAlmostEqual(both["standing_total_gbp"], 1.23, places=2)

    def test_its_import_cost_is_in_no_figure_and_the_total_says_it_is_short(self):
        week = self._week([M._hist_row(3, home_kwh=20.0), _unpriced(2, home_kwh=20.0)])
        self.assertEqual(week["import_total_gbp"], 6.1, "25 kWh at 24.4p: the one priced day only")
        self.assertEqual(week["import_kwh"], 25.0)
        self.assertEqual(week["import_unknown_days"], 1)
        self.assertEqual(week["import_unknown_kwh"], 25.0)
        self.assertTrue(week["incomplete"])

    def test_the_count_of_days_and_the_daily_averages_stay_on_the_priced_days(self):
        both = self._week([M._hist_row(3, home_kwh=20.0), _unpriced(2, home_kwh=20.0)])
        one  = self._week([M._hist_row(3, home_kwh=20.0)])
        self.assertEqual(both["days"], 1)
        for key in ("import_avg_gbp", "export_avg_gbp", "net_avg_gbp", "benefit_avg_gbp",
                    "no_solar_avg_gbp", "elec_whole_house_avg_gbp"):
            self.assertEqual(both[key], one[key], key)

    def test_the_row_still_reads_as_benefit_equals_grid_only_less_bill_plus_export(self):
        week = self._week([M._hist_row(3, home_kwh=20.0), _unpriced(2, home_kwh=20.0)])
        self.assertAlmostEqual(week["benefit_total_gbp"],
                               week["no_solar_total_gbp"] - week["elec_whole_house_total_gbp"]
                               + week["export_total_gbp"], delta=0.011)

    def test_a_week_with_no_priced_day_has_no_import_figure_and_never_a_zero(self):
        week = self._week([_unpriced(2, home_kwh=20.0, elec_standing_p_day=62.0)])
        self.assertEqual(week["days"], 0)
        for key in ("import_total_gbp", "net_total_gbp", "benefit_total_gbp",
                    "no_solar_total_gbp", "elec_whole_house_total_gbp", "import_avg_gbp"):
            self.assertIsNone(week[key], key)
        self.assertEqual(week["export_total_gbp"], 0.45)
        self.assertEqual(week["standing_total_gbp"], 0.62)
        self.assertEqual(week["import_unknown_days"], 1)
        self.assertTrue(week["incomplete"])

    def test_a_fully_priced_week_and_an_empty_one_are_not_marked_short(self):
        full = self._week([M._hist_row(3, home_kwh=20.0), M._hist_row(2, home_kwh=20.0)])
        self.assertFalse(full["incomplete"])
        self.assertEqual(full["import_unknown_days"], 0)
        self.assertEqual(full["days"], 2)
        empty = self._week([])
        self.assertFalse(empty["incomplete"])
        self.assertEqual(empty["import_unknown_days"], 0)
        self.assertIsNone(empty["export_total_gbp"])

    def test_the_calendar_month_keeps_it_the_same_way(self):
        E = _p1_econ([M._hist_row(3, home_kwh=20.0), _unpriced(2, home_kwh=20.0)])
        december = E._calendar_months_summary(15.0, 13.0, year=2026)["months"][11]
        self.assertEqual(december["days"], 1)
        self.assertEqual(december["export_total_gbp"], 0.9)
        self.assertEqual(december["import_total_gbp"], 6.1)
        self.assertTrue(december["incomplete"])
        self.assertFalse(E._calendar_months_summary(15.0, 13.0, year=2026)["months"][10]["incomplete"])

    def test_yesterdays_card_is_not_priced_at_the_band_in_force_now(self):
        E = _p1_econ([_unpriced(1, home_kwh=20.0)])
        card, day = E._yesterday_economics(15.0, 13.0)
        self.assertEqual(day, M._hist_day(1))
        self.assertIsNone(card["import_cost_gbp"], "25 kWh were priced at tonight's 13p")
        self.assertIsNone(card["net_today_gbp"])
        self.assertIsNone(card["solar_benefit_gbp"])
        self.assertIsNone(card["no_solar_cost_gbp"])
        self.assertIsNone(card["import_rate_p"])
        self.assertEqual(card["export_revenue_gbp"], 0.45)

    def test_a_priced_yesterday_reads_as_it_always_did(self):
        E = _p1_econ([M._hist_row(1, home_kwh=20.0)])
        card, _ = E._yesterday_economics(15.0, 13.0)
        self.assertEqual(card["import_cost_gbp"], 6.1)
        self.assertEqual(card["export_revenue_gbp"], 0.45)

    def test_the_log_line_no_longer_promises_that_the_day_will_settle(self):
        E = _p1_econ([M._hist_row(3), _unpriced(2)])
        E._settle_whole_house_costs()
        said = [str(c.args[0]) for c in E.logger.info.call_args_list
                if "no import price" in str(c.args[0])]
        self.assertEqual(len(said), 1, said)
        self.assertIn("4 December", said[0])
        self.assertNotIn("It settles once", said[0])
        self.assertNotIn("settles once", said[0])
        self.assertIn("unknown", said[0])
        self.assertIn("export income", said[0])
        self.assertTrue(said[0].isascii())

    def _month_variables(self, month):
        import types as _types
        p = DE._mk(_tmpdirs.mkdtemp())
        p._ensure_var = lambda name, fid: name
        p._cost_vars_economics = lambda: {"periods": {"month": month}}
        writes = {}
        had  = hasattr(plugin.indigo, "variable")
        orig = getattr(plugin.indigo, "variable", None)
        plugin.indigo.variable = _types.SimpleNamespace(
            updateValue=lambda vid, val: writes.__setitem__(vid, val))
        try:
            p._write_cost_variables(0)
        finally:
            if had:
                plugin.indigo.variable = orig
            else:
                delattr(plugin.indigo, "variable")
        return writes

    def test_a_month_of_unpriced_days_does_not_publish_a_cost_of_nought(self):
        month = self._week([_unpriced(2, home_kwh=20.0, elec_standing_p_day=62.0)])
        written = self._month_variables(month)
        self.assertNotIn("elec_month_cost_gbp", written,
                         "an unknown import cost was published as 0.00")
        self.assertNotIn("elec_month_kwh", written)
        self.assertEqual(written["export_month_revenue_gbp"], "0.45")

    def test_a_month_with_no_rows_at_all_still_starts_at_nought(self):
        written = self._month_variables(self._week([]))
        self.assertEqual(written["elec_month_cost_gbp"], "0.00")
        self.assertEqual(written["export_month_revenue_gbp"], "0.00")


def _flux_day_prices(day_start=_P1_START):
    """Flux's five stretches for one GMT day: 14p from 2am to 5am, 34p from 4pm to 7pm."""
    def at(hour):
        return day_start + timedelta(hours=hour)
    return [(at(0), at(2), 24.0), (at(2), at(5), 14.0), (at(5), at(16), 24.0),
            (at(16), at(19), 34.0), (at(19), at(24), 24.0)]


def _half_hours(day_start=_P1_START, **kwh_at):
    """48 readings for the day; `h0230=9.0` puts 9 kWh in the half hour from 2:30am."""
    out = []
    for i in range(48):
        a   = day_start + timedelta(minutes=30 * i)
        key = f"h{a.hour:02d}{a.minute:02d}"
        out.append((a, a + timedelta(minutes=30), float(kwh_at.get(key, 0.0))))
    return out


class _AgreementOctopus:
    """Stands in for the Octopus client: the two questions the pricing asks."""

    def __init__(self, prices=None, halfhours=None, on_prices=None):
        self.prices, self.halfhours, self.on_prices = prices, halfhours, on_prices
        self.price_asks, self.halfhour_asks = [], []

    def get_import_prices_for_day(self, date_str):
        self.price_asks.append(date_str)
        if self.on_prices:
            self.on_prices(date_str)
        if isinstance(self.prices, Exception):
            raise self.prices
        return self.prices

    def get_import_halfhours_for_date(self, date_str):
        self.halfhour_asks.append(date_str)
        return self.halfhours


def _own_record(folder, rows):
    """The plugin's own half-hour record, with (start, end, import kWh) rows."""
    con = sqlite3.connect(os.path.join(folder, "energy_timeseries.db"))
    con.execute("CREATE TABLE halfhourly (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "slot_start TEXT NOT NULL UNIQUE, slot_end TEXT NOT NULL, "
                "grid_import_kwh REAL NOT NULL DEFAULT 0.0, "
                "grid_export_kwh REAL NOT NULL DEFAULT 0.0, "
                "pv_kwh REAL NOT NULL DEFAULT 0.0, home_kwh REAL NOT NULL DEFAULT 0.0)")
    con.executemany("INSERT INTO halfhourly (slot_start, slot_end, grid_import_kwh) "
                    "VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()


class TestPoint1ADayIsPricedOnTheAgreementOfThatDay(unittest.TestCase):
    """A day our own weighing can never clear is priced from the agreement that was
    in force on it, and then it can settle."""

    def _plugin(self, rows, octo, why="before agreement"):
        p = DE._mk(_tmpdirs.mkdtemp())
        M._write_hist(p.data_dir, rows)
        p.octopus = octo
        p._banded_rate_for_day = MagicMock(return_value=(None, why))
        return p

    def _row(self, p, day=_P1_DAY):
        return {r["date"]: r for r in M._read_hist(p.data_dir)}[day]

    def test_a_day_on_the_old_single_price_tariff_takes_that_price_and_settles(self):
        octo = _AgreementOctopus(prices=[(_P1_START, _P1_START + timedelta(days=1), 26.21)])
        p = self._plugin([_unpriced(2)], octo)
        with patch.object(plugin, "log") as said:
            self.assertEqual(p._reprice_provisional_days(), 1)
            self.assertEqual(p._reprice_provisional_days(), 0, "priced twice")
        row = self._row(p)
        self.assertEqual(row["rate_today_p"], 26.21)
        self.assertEqual(row["import_rate_basis"], "agreement")
        self.assertEqual(octo.halfhour_asks, [], "one price needs no weighing")
        self.assertIn("26.21p", M._logged(said))
        self.assertIn("4 December", M._logged(said))
        self.assertTrue(M._logged(said).isascii())
        settled = economics.Economics._settled_cost_fields(row, 20.0, 0.0, None, M._LEDGER)
        self.assertTrue(settled["cost_settled"])
        self.assertEqual(settled["elec_unit_cost_gbp"], 5.24)      # 20 kWh at 26.21p

    def test_a_banded_day_with_no_record_of_ours_is_weighed_by_octopuss_half_hours(self):
        octo = _AgreementOctopus(prices=_flux_day_prices(),
                                 halfhours=_half_hours(h0230=9.0, h1700=1.0))
        p = self._plugin([_unpriced(2)], octo, why="no series")
        self.assertEqual(p._reprice_provisional_days(), 1)
        row = self._row(p)
        self.assertEqual(row["rate_today_p"], 16.0)                # (9 x 14p + 1 x 34p) / 10
        self.assertEqual(row["import_rate_basis"], "agreement-metered")

    def test_our_own_half_hour_record_is_used_first_where_there_is_one(self):
        octo = _AgreementOctopus(prices=_flux_day_prices(), halfhours=_half_hours(h1700=5.0))
        p = self._plugin([_unpriced(2)], octo)
        _own_record(p.data_dir, [(f"{_P1_DAY}T02:00:00", f"{_P1_DAY}T02:30:00", 6.0),
                                 (f"{_P1_DAY}T12:00:00", f"{_P1_DAY}T12:30:00", 4.0)])
        self.assertEqual(p._reprice_provisional_days(), 1)
        row = self._row(p)
        self.assertEqual(row["rate_today_p"], 18.0)                # (6 x 14p + 4 x 24p) / 10
        self.assertEqual(row["import_rate_basis"], "agreement")
        self.assertEqual(octo.halfhour_asks, [])

    def test_a_day_that_imported_nothing_takes_the_hours_weighted_mean(self):
        octo = _AgreementOctopus(prices=_flux_day_prices(), halfhours=_half_hours())
        p = self._plugin([_unpriced(2, grid_import_kwh=0.0)], octo, why="no series")
        self.assertEqual(p._reprice_provisional_days(), 1)
        row = self._row(p)
        self.assertEqual(row["rate_today_p"], 24.0)    # 18 h at 24p, 3 h at 14p, 3 h at 34p
        self.assertEqual(row["import_rate_basis"], "time-average")

    def test_while_the_prices_are_not_known_the_day_stays_unknown_and_is_not_asked_again(self):
        octo = _AgreementOctopus(prices=None)
        p = self._plugin([_unpriced(2)], octo)
        self.assertEqual(p._reprice_provisional_days(), 0)
        self.assertEqual(p._reprice_provisional_days(), 0)
        row = self._row(p)
        self.assertIsNone(row["rate_today_p"])
        self.assertEqual(row["import_rate_basis"], "estimated")
        self.assertEqual(octo.price_asks, [_P1_DAY], "asked again at the very next refresh")
        p._agreement_price_asked[_P1_DAY] -= p.AGREEMENT_PRICE_RETRY_S + 1
        p._reprice_provisional_days()
        self.assertEqual(octo.price_asks, [_P1_DAY, _P1_DAY], "never asked again")

    def test_half_hours_that_are_not_all_in_leave_the_day_unknown(self):
        octo = _AgreementOctopus(prices=_flux_day_prices(), halfhours=None)
        p = self._plugin([_unpriced(2)], octo, why="no series")
        self.assertEqual(p._reprice_provisional_days(), 0)
        row = self._row(p)
        self.assertIsNone(row["rate_today_p"], "a part day was weighed, or a price made up")
        self.assertEqual(row["import_rate_basis"], "estimated")

    def test_an_octopus_that_raises_leaves_the_day_unknown(self):
        p = self._plugin([_unpriced(2)], _AgreementOctopus(prices=RuntimeError("down")))
        self.assertEqual(p._reprice_provisional_days(), 0)
        self.assertIsNone(self._row(p)["rate_today_p"])

    def test_only_a_few_days_are_asked_about_in_one_run_and_the_rest_at_the_next(self):
        octo = _AgreementOctopus(prices=None)
        p = self._plugin([_unpriced(n) for n in (6, 5, 4, 3, 2)], octo)
        p._reprice_provisional_days()
        self.assertEqual(len(octo.price_asks), p.AGREEMENT_PRICE_DAYS_PER_RUN)
        p._reprice_provisional_days()
        self.assertEqual(sorted(octo.price_asks), sorted(M._hist_day(n) for n in (6, 5, 4, 3, 2)))

    def test_octopus_is_asked_with_the_history_lock_free_and_a_new_row_is_kept(self):
        seen = {}

        def _during(date_str):
            got = []

            def _try():                      # another thread: the lock is re-entrant
                took = economics.DAILY_HISTORY_LOCK.acquire(timeout=2)
                got.append(took)
                if took:
                    economics.DAILY_HISTORY_LOCK.release()
            worker = threading.Thread(target=_try)
            worker.start()
            worker.join(5)
            seen["free"] = bool(got and got[0])
            # ... and midnight writes a new row while Octopus is answering.
            M._write_hist(p.data_dir, M._read_hist(p.data_dir) + [M._hist_row(1)])

        octo = _AgreementOctopus(prices=[(_P1_START, _P1_START + timedelta(days=1), 26.21)],
                                 on_prices=_during)
        p = self._plugin([_unpriced(2)], octo)
        self.assertEqual(p._reprice_provisional_days(), 1)
        self.assertTrue(seen["free"], "the history lock was held across the request")
        rows = {r["date"]: r for r in M._read_hist(p.data_dir)}
        self.assertEqual(rows[_P1_DAY]["rate_today_p"], 26.21)
        self.assertIn(M._hist_day(1), rows, "the row written during the request was lost")

    def test_an_export_side_gap_and_a_provisional_day_are_not_sent_this_way(self):
        octo = _AgreementOctopus(prices=[(_P1_START, _P1_START + timedelta(days=1), 26.21)])
        p = self._plugin([
            M._hist_row(3, export_rate_p=None, export_rate_basis="estimated"),
            M._hist_row(2, rate_today_p=20.0, import_rate_basis="provisional")], octo)
        self.assertEqual(p._reprice_provisional_days(), 0)
        self.assertEqual(octo.price_asks, [])
        rows = {r["date"]: r for r in M._read_hist(p.data_dir)}
        self.assertEqual(rows[_P1_DAY]["rate_today_p"], 20.0)
        self.assertEqual(rows[_P1_DAY]["import_rate_basis"], "provisional")

    def test_a_day_our_own_weighing_can_clear_never_reaches_octopus(self):
        octo = _AgreementOctopus(prices=_flux_day_prices())
        p = self._plugin([_unpriced(2)], octo)
        p._banded_rate_for_day = MagicMock(return_value=(21.37, "weighted"))
        self.assertEqual(p._reprice_provisional_days(), 1)
        self.assertEqual(self._row(p)["import_rate_basis"], "weighted")
        self.assertEqual(octo.price_asks, [])


class TestPoint1OctopusPricesAndHalfHoursForOneDay(unittest.TestCase):
    """The two questions, asked of a stubbed Octopus."""

    def _api(self, account=M._ACCOUNT, current=None, slots=None, failed=False):
        api = M._octo()
        api.get_current_tariff = MagicMock(return_value=current or {
            "tariff_key": "flux", "product_code": "FLUX-IMPORT-23-02-14",
            "tariff_code": "E-1R-FLUX-IMPORT-23-02-14-F"})
        api._api_get = MagicMock(return_value=account)
        asked = []

        def _schedule(product, tariff, day, failed_as_none=False):
            asked.append((product, tariff, day))
            if failed:
                return None
            if slots is not None:
                return slots(day)
            start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
            if "SILVER" in product:
                return [{"valid_from": (start - timedelta(hours=1)).isoformat(),
                         "valid_to": (start + timedelta(hours=23)).isoformat(),
                         "value_inc_vat": 26.21}]
            return self._flux_slots(start)
        api._fetch_rate_schedule = _schedule
        return api, asked

    @staticmethod
    def _flux_slots(start, hole=False, open_ended=False):
        """What the endpoint returns for a GMT day: the stretches that overlap it."""
        def slot(a, b, price):
            return {"valid_from": (start + timedelta(hours=a)).isoformat().replace("+00:00", "Z"),
                    "valid_to": (None if b is None
                                 else (start + timedelta(hours=b)).isoformat().replace("+00:00", "Z")),
                    "value_inc_vat": price}
        slots = [slot(-5, 2, 24.0), slot(2, 5, 14.0), slot(5, 16, 24.0),
                 slot(16, 19, 34.0), slot(19, None if open_ended else 26, 24.0)]
        if hole:
            del slots[2]
        return slots

    def test_a_day_on_the_old_tariff_is_one_price_from_midnight_to_midnight_in_london(self):
        api, asked = self._api()
        got = api.get_import_prices_for_day("2026-09-06")
        self.assertEqual(asked[0][:2], ("SILVER-25-04-01", "E-1R-SILVER-25-04-01-F"))
        self.assertEqual(got, [(datetime(2026, 9, 5, 23, tzinfo=timezone.utc),
                                datetime(2026, 9, 6, 23, tzinfo=timezone.utc), 26.21)])

    def test_a_flux_day_is_its_five_stretches_cut_to_the_day(self):
        api, asked = self._api()
        got = api.get_import_prices_for_day("2026-12-04")
        self.assertIn("FLUX", asked[0][0])
        self.assertEqual([(a.hour, round((b - a).total_seconds() / 3600), p) for a, b, p in got],
                         [(0, 2, 24.0), (2, 3, 14.0), (5, 11, 24.0), (16, 3, 34.0), (19, 5, 24.0)])
        self.assertEqual(got[0][0], _P1_START)
        self.assertEqual(got[-1][1], _P1_START + timedelta(days=1))

    def test_a_price_with_no_end_runs_to_the_end_of_the_day(self):
        api, _ = self._api(slots=lambda day: self._flux_slots(
            datetime(day.year, day.month, day.day, tzinfo=timezone.utc), open_ended=True))
        got = api.get_import_prices_for_day("2026-12-04")
        self.assertEqual(got[-1][1], _P1_START + timedelta(days=1))

    def test_a_hole_in_what_was_published_gives_no_prices(self):
        api, _ = self._api(slots=lambda day: self._flux_slots(
            datetime(day.year, day.month, day.day, tzinfo=timezone.utc), hole=True))
        self.assertIsNone(api.get_import_prices_for_day("2026-12-04"))

    def test_a_row_that_cannot_be_read_gives_no_prices(self):
        def _bad(day):
            slots = self._flux_slots(datetime(day.year, day.month, day.day, tzinfo=timezone.utc))
            slots[1]["value_inc_vat"] = None
            return slots
        api, _ = self._api(slots=_bad)
        self.assertIsNone(api.get_import_prices_for_day("2026-12-04"))

    def test_a_fetch_that_failed_or_came_back_empty_gives_no_prices(self):
        api, _ = self._api(failed=True)
        self.assertIsNone(api.get_import_prices_for_day("2026-12-04"))
        api, _ = self._api(slots=lambda day: [])
        self.assertIsNone(api.get_import_prices_for_day("2026-12-04"))

    def test_a_forced_tariff_or_an_unreadable_account_gives_no_prices(self):
        api, asked = self._api(current={"tariff_key": "agile", "product_code": "AGILE-24-10-01",
                                        "tariff_code": "E-1R-AGILE-24-10-01-F", "overridden": True})
        self.assertIsNone(api.get_import_prices_for_day("2026-12-04"))
        api2, asked2 = self._api(account=None)
        self.assertIsNone(api2.get_import_prices_for_day("2026-12-04"))
        self.assertEqual(asked + asked2, [])

    def test_a_day_the_agreement_changed_part_way_through_gives_no_prices(self):
        account = {"properties": [{"electricity_meter_points": [
            {"mpan": "1000000000001", "is_export": False, "agreements": [
                {"tariff_code": "E-1R-SILVER-25-04-01-F",
                 "valid_from": "2025-04-01T00:00:00+01:00", "valid_to": "2026-12-04T12:00:00Z"},
                {"tariff_code": "E-1R-FLUX-IMPORT-23-02-14-F",
                 "valid_from": "2026-12-04T12:00:00Z", "valid_to": None}]}]}]}
        api, asked = self._api(account)
        self.assertIsNone(api.get_import_prices_for_day("2026-12-04"))
        self.assertEqual(asked, [])

    def test_a_date_that_is_not_a_date_gives_no_prices(self):
        api, _ = self._api()
        self.assertIsNone(api.get_import_prices_for_day("yesterday"))
        self.assertIsNone(api.get_import_prices_for_day(None))

    # ---- the half hours ----

    @staticmethod
    def _readings(start, count, kwh=0.25, skip=()):
        out = []
        for i in range(count):
            if i in skip:
                continue
            a = start + timedelta(minutes=30 * i)
            out.append({"interval_start": a.isoformat().replace("+00:00", "Z"),
                        "interval_end": (a + timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
                        "consumption": kwh})
        return out

    def _meter(self, readings):
        api = M._octo()
        api._paginate = MagicMock(return_value=readings)
        return api

    def test_a_whole_day_of_readings_comes_back_in_order(self):
        api = self._meter(list(reversed(self._readings(_P1_START, 48))))
        got = api.get_import_halfhours_for_date("2026-12-04")
        self.assertEqual(len(got), 48)
        self.assertEqual(got[0], (_P1_START, _P1_START + timedelta(minutes=30), 0.25))
        self.assertEqual(got[-1][1], _P1_START + timedelta(days=1))

    def test_the_half_hour_octopus_adds_at_the_end_is_not_counted(self):
        api = self._meter(self._readings(_P1_START, 49, skip=(10,)))
        self.assertIsNone(api.get_import_halfhours_for_date("2026-12-04"),
                          "next day's first half hour made up for a missing one")
        api = self._meter(self._readings(_P1_START, 49))
        self.assertEqual(len(api.get_import_halfhours_for_date("2026-12-04")), 48)

    def test_a_day_one_reading_short_gives_nothing(self):
        api = self._meter(self._readings(_P1_START, 48, skip=(47,)))
        self.assertIsNone(api.get_import_halfhours_for_date("2026-12-04"))

    def test_the_night_the_clocks_go_back_wants_fifty(self):
        start = datetime(2026, 10, 24, 23, tzinfo=timezone.utc)       # midnight BST, 25 October
        self.assertIsNone(self._meter(self._readings(start, 48)).get_import_halfhours_for_date("2026-10-25"))
        self.assertEqual(len(self._meter(self._readings(start, 50)).get_import_halfhours_for_date("2026-10-25")), 50)

    def test_a_reading_that_cannot_be_read_or_a_failed_fetch_gives_nothing(self):
        bad = self._readings(_P1_START, 48)
        bad[5]["consumption"] = None
        self.assertIsNone(self._meter(bad).get_import_halfhours_for_date("2026-12-04"))
        api = M._octo()
        api._paginate = MagicMock(side_effect=RuntimeError("down"))
        self.assertIsNone(api.get_import_halfhours_for_date("2026-12-04"))


# ============================================================
# Point 9 (finding 118's zero): a figure with no reading since midnight
# ============================================================

import vpp_ledger                              # noqa: E402

_DAY_KEYS = ("pv_daily_kwh", "grid_import_daily_kwh", "grid_export_daily_kwh",
             "home_daily_kwh", "battery_charge_daily_kwh", "battery_discharge_daily_kwh")


def _new_day_unread(tmp=None):
    """A plugin just past midnight with the inverter unreadable: the midnight task
    has run, and nothing has been read for the new day."""
    p = DE._mk(tmp or _tmpdirs.mkdtemp())
    for key in _DAY_KEYS:
        p.store[key] = 31.5                      # yesterday's totals
    with patch.object(plugin, "_local_today_str", return_value=DE.D1):
        p._project_daily_energy(new_day=True)
    return p


def _then_read(p, **kw):
    """Two readings on the new day, so that every figure is known."""
    with patch.object(plugin, "_local_today_str", return_value=DE.D1):
        p._observe_energy_counters(DE._data(read_at=DE.MID_D1 + 20, **kw))
        p._observe_energy_counters(DE._data(pv=7612.5, home=4008.25, imp=58.0, exp=3594.0,
                                            chg=2471.0, dis=2390.75,
                                            read_at=DE.MID_D1 + 7200, **kw))
    return p


class _StateCatcher:
    """A device that keeps what was written to it."""

    def __init__(self):
        self.written = {}
        self.states  = {}

    def updateStatesOnServer(self, states):
        for st in states:
            self.written[st["key"]] = st["value"]

    def updateStateOnServer(self, key, value=None, **kw):
        self.written[key] = value

    def updateStateImageOnServer(self, *a, **kw):
        pass


class TestPoint9AFigureWithNoReadingIsNotNought(unittest.TestCase):

    def test_the_store_holds_a_placeholder_and_the_reader_says_not_known(self):
        p = _new_day_unread()
        for key in _DAY_KEYS:
            self.assertEqual(p.store[key], 0.0)
            self.assertIsNone(p._day_kwh(key), key)

    def test_once_read_the_reader_gives_the_figure_and_nought_is_a_real_nought(self):
        p = _then_read(_new_day_unread())
        self.assertEqual(p._day_kwh("pv_daily_kwh"), 12.5)
        self.assertEqual(p._day_kwh("grid_import_daily_kwh"), 1.0)
        self.assertEqual(p.store["energy_keys_awaited"], [])
        p.store["grid_import_daily_kwh"] = 0.0
        self.assertEqual(p._day_kwh("grid_import_daily_kwh"), 0.0)

    def test_a_value_that_is_not_a_number_is_not_known_either(self):
        p = _then_read(_new_day_unread())
        for bad in (None, "", "n/a", float("nan"), float("inf")):
            p.store["pv_daily_kwh"] = bad
            self.assertIsNone(p._day_kwh("pv_daily_kwh"), repr(bad))

    def test_the_planner_is_not_told_the_house_has_used_nothing(self):
        p = _new_day_unread()
        with patch.object(plugin, "_local_today_str", return_value=DE.D1):
            # Readings arrive, but not the house counter nor the solar one, so the
            # house figure can be neither read nor worked out from the others.
            drop = ("homeLifetimeKwh", "pvLifetimeKwh")
            p._observe_energy_counters(DE._data(read_at=DE.MID_D1 + 20, drop=drop))
            p._observe_energy_counters(DE._data(imp=58.0, read_at=DE.MID_D1 + 7200, drop=drop))
            self.assertEqual(p._day_kwh("grid_import_daily_kwh"), 1.0)
            self.assertIsNone(p._home_today_measured_kwh(),
                              "the planner was handed 0 kWh of house use as a measurement")

    def test_the_variables_are_left_empty_not_written_as_nought(self):
        p = _new_day_unread()
        p._sigenergy_folder_id = lambda: 1
        p._write_cost_variables = MagicMock()
        written = {}
        with patch.object(plugin, "_write_var",
                          side_effect=lambda owner, name, fid, value, **kw: written.__setitem__(name, value)):
            plugin.Plugin._write_energy_summary_variables(p)
            for name in ("sigen_today_pv_kwh", "sigen_today_import_kwh", "sigen_today_export_kwh",
                         "sigen_today_home_kwh", "sigen_today_self_suff_pct"):
                self.assertEqual(written[name], "", name)
            _then_read(p)
            plugin.Plugin._write_energy_summary_variables(p)
        self.assertEqual(written["sigen_today_pv_kwh"], "12.5")
        self.assertEqual(written["sigen_today_import_kwh"], "1.0")
        self.assertEqual(written["sigen_today_self_suff_pct"], "87.9")   # 1 kWh of 8.25 from the grid

    def _device_after(self, p):
        dev = _StateCatcher()
        p._find_device = lambda which: dev
        p._pack_count = lambda: 4
        p._update_inverter_device({"batterySoc": 55.0, "gridStatus": "On-grid",
                                   "lastUpdate": "now"})
        return dev.written

    def test_the_number_states_are_not_written_until_there_is_a_reading(self):
        p = _new_day_unread()
        written = self._device_after(p)
        self.assertEqual(written["batterySoc"], 55.0)            # the write itself happened
        for state in ("pvDailyKwh", "gridDailyImportKwh", "gridDailyExportKwh", "homeDailyKwh",
                      "batteryDailyChargeKwh", "batteryDailyDischargeKwh"):
            self.assertNotIn(state, written, f"{state} was written as a reading of 0")
        written = self._device_after(_then_read(p))
        self.assertEqual(written["pvDailyKwh"], 12.5)
        self.assertEqual(written["gridDailyImportKwh"], 1.0)
        self.assertEqual(written["homeDailyKwh"], 8.25)

    def test_which_figures_are_awaited_survives_a_restart(self):
        tmp = _tmpdirs.mkdtemp()
        p = _new_day_unread(tmp)
        p.store["today_date"] = DE.D1
        path = os.path.join(tmp, "accumulators.json")
        plugin.Plugin._save_accumulators_locked(p, path)
        q = DE._mk(tmp)
        with patch.object(plugin, "_local_today_str", return_value=DE.D1), \
             patch.object(plugin, "log"):
            q._load_accumulators()
        self.assertEqual(sorted(q.store["energy_keys_awaited"]), sorted(_DAY_KEYS))
        self.assertIsNone(q._day_kwh("grid_export_daily_kwh"),
                          "after the restart the placeholder read as a real 0")

    def test_a_damaged_list_in_the_saved_file_marks_nothing_else(self):
        tmp = _tmpdirs.mkdtemp()
        p = _then_read(_new_day_unread(tmp))
        p.store["today_date"] = DE.D1
        path = os.path.join(tmp, "accumulators.json")
        plugin.Plugin._save_accumulators_locked(p, path)
        with open(path, encoding="utf-8") as fh:
            saved = json.load(fh)
        for bad in ("pv_daily_kwh", ["peak_soc", 7, "pv_daily_kwh"], {"a": 1}, None):
            saved["energy_keys_awaited"] = bad
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(saved, fh)
            q = DE._mk(tmp)
            with patch.object(plugin, "_local_today_str", return_value=DE.D1), \
                 patch.object(plugin, "log"):
                q._load_accumulators()
            want = ["pv_daily_kwh"] if isinstance(bad, list) else []
            self.assertEqual(q.store["energy_keys_awaited"], want, repr(bad))

    def test_the_menu_says_not_known_yet(self):
        p = _new_day_unread()
        dev = _StateCatcher()
        dev.states = {"batterySoc": 55, "emsWorkMode": "Self Consumption", "pvPowerWatts": "0",
                      "gridPowerWatts": "0", "currentAction": "hold", "currentReason": "",
                      "dawnViable": "", "socAtDawn": "", "remainingTodayKwh": "3.0",
                      "correctedTodayKwh": "5", "correctedTomorrowKwh": "6",
                      "tariffActive": "Flux", "rateToday": "", "rateTomorrow": ""}
        p._find_device = lambda which: dev
        with patch.object(plugin, "log") as said:
            p.menuShowTodaySummary()
        text = M._logged(said)
        self.assertEqual(text.count("not known yet"), 4, text)
        self.assertNotIn("0.00 kWh", text)
        self.assertNotIn("self-sufficient", text, "an unknown import was praised as no grid draw")

    # ---- the free hour ----

    def test_a_free_hour_is_not_measured_from_a_placeholder(self):
        p = _new_day_unread()
        p.store.update({"happy_hour_anchor_kwh": 0.0, "happy_hour_import_active": True})
        for name in ("_note_free_hour_kwh", "_restore_import_cutoff", "_happy_hour_result_note"):
            setattr(p, name, MagicMock())
        with patch.object(plugin, "log") as said:
            p._end_happy_hour_import("the window ended")
        p._note_free_hour_kwh.assert_not_called()
        self.assertIn("amount unknown", M._logged(said))
        self.assertIsNone(p._happy_hour_result_note.call_args.args[0])

    # ---- today's money ----

    def test_todays_bill_is_not_worked_out_on_nought_kwh(self):
        folder = _tmpdirs.mkdtemp()
        M._write_hist(folder, [M._hist_row(2)])
        E = economics.Economics(folder, octopus=M._LedgerOnTheCheapBand(),
                                now_fn=lambda: M._SETTLE_NOW)
        E.logger = MagicMock()
        self.assertIsNone(E._whole_house_summary(24.0, 15.0, today_import_kwh=None,
                                                 today_export_kwh=3.0)["today"])
        known = E._whole_house_summary(24.0, 15.0, today_import_kwh=0.0, today_export_kwh=3.0)
        self.assertIsNotNone(known["today"], "a real 0 kWh day lost its card")

    def test_the_plugin_hands_the_card_not_known_and_not_nought(self):
        p = _new_day_unread()
        engine = MagicMock()
        with patch.object(plugin.Plugin, "_econ", new=engine):
            p._whole_house_summary(24.0, 15.0)
        kwargs = engine._whole_house_summary.call_args.kwargs
        self.assertIsNone(kwargs["today_import_kwh"])
        self.assertIsNone(kwargs["today_export_kwh"])

    # ---- the day's permanent record ----

    def test_the_snapshot_of_a_day_never_read_says_which_figures_are_placeholders(self):
        p = _new_day_unread()
        snap = p._energy_projection_snapshot(DE.D1)
        self.assertEqual(sorted(snap["unknown"]),
                         sorted(["pv", "gridImport", "gridExport", "home",
                                 "batteryCharge", "batteryDischarge"]))
        self.assertEqual(_then_read(p)._energy_projection_snapshot(DE.D1)["unknown"], [])

    def test_the_totals_leave_such_a_days_imports_unknown(self):
        E = _p1_econ([M._hist_row(3, home_kwh=20.0),
                      M._hist_row(2, home_kwh=0.0, grid_import_kwh=0.0, grid_export_kwh=0.0,
                                  energy_unknown=["gridExport", "gridImport", "home"])])
        week = E._period_economics_summary(15.0, 13.0)["week"]
        self.assertEqual(week["days"], 1, "a day of placeholder noughts was counted as a free day")
        self.assertEqual(week["import_unknown_days"], 1)
        self.assertTrue(week["incomplete"])
        self.assertEqual(week["import_avg_gbp"], 6.1)

    def test_such_a_day_is_not_frozen_as_settled_with_no_export_income(self):
        folder = _tmpdirs.mkdtemp()
        M._write_hist(folder, [M._hist_row(3),
                               M._hist_row(2, grid_export_kwh=0.0, energy_unknown=["gridExport"])])
        octo = M._LedgerOnTheCheapBand()
        E = economics.Economics(folder, octopus=octo, now_fn=lambda: M._SETTLE_NOW)
        E.logger = MagicMock()
        E._settle_whole_house_costs()
        rows = {r["date"]: r for r in M._read_hist(folder)}
        self.assertTrue(rows[M._hist_day(3)].get("cost_settled"))
        self.assertFalse(rows[M._hist_day(2)].get("cost_settled"))
        self.assertNotIn(M._hist_day(2), octo.asked)


class TestPoint9TheVppWindowIsNotMeasuredFromAPlaceholder(unittest.TestCase):

    START = datetime(2026, 11, 3, 17, 0, tzinfo=timezone.utc)
    END   = datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc)

    def test_a_window_that_starts_with_no_reading_has_no_anchor_and_says_so(self):
        p = _new_day_unread()
        with patch.object(plugin, "vpp_log") as said:
            p._anchor_vpp_export()
        self.assertIsNone(p.store["vpp_export_start_kwh"],
                          "the window was anchored on a placeholder 0")
        self.assertIn("not known", M._logged(said))
        _then_read(p)
        self.assertIsNone(p._vpp_export_so_far(),
                          "everything exported since midnight was credited to the window")

    def test_a_window_that_starts_on_a_real_reading_is_measured_as_before(self):
        p = _then_read(_new_day_unread())                        # 4 kWh exported so far
        with patch.object(plugin, "vpp_log") as said:
            p._anchor_vpp_export()
        self.assertEqual(p.store["vpp_export_start_kwh"], 4.0)
        self.assertEqual(M._logged(said), "")
        p.store["grid_export_daily_kwh"] = 7.5
        self.assertEqual(p._vpp_export_so_far(), 3.5)

    def test_a_window_whose_counter_stops_being_known_ends_with_no_figure(self):
        stored = M._event(self.START, self.END)
        p = M._vpp_plugin(_tmpdirs.mkdtemp(), plugin.VPP_ACTIVE, stored)
        p.store["energy_keys_awaited"] = ["grid_export_daily_kwh"]   # midnight, unreadable
        p.store["grid_export_daily_kwh"] = 0.0
        for name in ("_summarise_vpp_event", "_flux_window_ended", "_vpp_event_log_path"):
            setattr(p, name, MagicMock(return_value=os.path.join(p.data_dir, "ev.jsonl")))
        p.modbus.connected = True
        p.modbus.set_self_consumption.return_value = True
        with M._Frozen(self.END + timedelta(minutes=2)), patch.object(plugin, "vpp_log") as said:
            p._end_vpp_export(self.END + timedelta(minutes=2), stored)
        self.assertIsNone(p.store["vpp_last_export_kwh"], "it read -8 kWh, or 0")
        self.assertIn("not known", M._logged(said))
        self.assertNotIn("-8", M._logged(said))
        with open(os.path.join(p.data_dir, "ev.jsonl"), encoding="utf-8") as fh:
            ended = json.loads(fh.read().strip().splitlines()[-1])
        self.assertIsNone(ended["export_kwh"])

    def test_the_day_just_ended_gives_no_export_total_when_it_was_never_read(self):
        p = _new_day_unread()
        self.assertIsNone(p._export_total_for_ended_day(DE.D1))
        p.store["energy_yesterday_projection"] = {"date": DE.D1, "gridExport": 0.0,
                                                  "unknown": ["gridExport"]}
        self.assertIsNone(p._export_total_for_ended_day(DE.D1))
        p.store["energy_yesterday_projection"] = {"date": DE.D1, "gridExport": 6.25, "unknown": []}
        self.assertEqual(p._export_total_for_ended_day(DE.D1), 6.25)

    def _summary(self, export_kwh, with_snapshots=True):
        tmp  = _tmpdirs.mkdtemp()
        path = os.path.join(tmp, "ev.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            if with_snapshots:
                for i in range(-2, 63):
                    fh.write(json.dumps({"type": "snapshot", "event_elapsed_secs": 60.0 * i,
                                         "pv_w": 0, "battery_w": -4000, "grid_w": -4000,
                                         "ems_work_mode": "Remote EMS", "driver": "self"}) + "\n")
            fh.write(json.dumps({"type": "event_ended", "export_kwh": export_kwh}) + "\n")
        p   = DE._mk(tmp)
        dev = _StateCatcher()
        p.store["vpp_is_daytime"] = False
        p._vpp_event_log_path = lambda ev: path
        p._find_device = lambda type_id: dev
        p._send_pushover = MagicMock()
        p._record_vpp_ledger_event = MagicMock()
        with patch.object(plugin, "vpp_log") as said:
            p._summarise_vpp_event({"start_time": self.START, "end_time": self.END,
                                    "duration_hrs": 1.0})
        return p, dev.written, M._logged(said)

    def test_the_summary_of_a_run_with_no_figure_does_not_say_nought(self):
        p, written, said = self._summary(None)
        self.assertNotIn("lastVppExportKwh", written, "an unknown export was written as 0.0")
        self.assertIsNone(p._record_vpp_ledger_event.call_args.args[1])
        self.assertIn("not known", said)
        self.assertNotIn("0.00 kWh over the whole run", said)
        title, body = p._send_pushover.call_args.args[:2]
        self.assertIn("4 kWh sold", title)                       # the paid hour was still measured
        self.assertTrue((title + body).replace(plugin.POUND, "").isascii())

    def test_with_neither_figure_the_notice_says_the_amount_is_not_known(self):
        p, written, said = self._summary(None, with_snapshots=False)
        title, body = p._send_pushover.call_args.args[:2]
        self.assertEqual(title, "VPP window done - amount not known")
        self.assertIn("could not be measured", body)
        self.assertNotIn("0 kWh", title + body)
        self.assertNotIn("lastVppExportKwh", written)

    def test_a_run_with_a_figure_reads_as_it_always_did(self):
        p, written, said = self._summary(4.24)
        self.assertEqual(written["lastVppExportKwh"], 4.24)
        self.assertEqual(p._record_vpp_ledger_event.call_args.args[1], 4.24)
        self.assertIn("4.24 kWh over the whole run", said)

    def test_the_ledger_keeps_a_run_with_no_figure_as_no_figure(self):
        ledger = vpp_ledger.record_local_event({}, self.START, self.END, None, 1.0)
        row = ledger["local"][0]
        self.assertIsNone(row["export_kwh"], "the ledger recorded a run that exported nothing")
        self.assertIsNone(row["estimate_gbp"])
        self.assertEqual(row["estimate_basis"], "none")
        row = vpp_ledger.record_local_event({}, self.START, self.END, None, 1.0,
                                            window_kwh=3.9)["local"][0]
        self.assertIsNone(row["export_kwh"])
        self.assertEqual(row["estimate_gbp"], 3.9)
        self.assertEqual(row["estimate_basis"], "window")
        row = vpp_ledger.record_local_event({}, self.START, self.END, 4.1, 1.0)["local"][0]
        self.assertEqual((row["export_kwh"], row["estimate_basis"]), (4.1, "run"))


class TestPoint9MidnightAndThePage(unittest.TestCase):

    def _midnight_in_a_window(self, anchor, drop=(), unread_start=False):
        p = DE._mk(_tmpdirs.mkdtemp(), store={"vpp_state": plugin.VPP_ACTIVE,
                                              "vpp_export_start_kwh": anchor})
        p._log_halfhourly_to_db = MagicMock()
        with patch.object(plugin, "_local_today_str", return_value=DE.D1):
            if unread_start:                     # the day began with nothing readable
                p._project_daily_energy(new_day=True)
            p._observe_energy_counters(DE._data(read_at=DE.MID_D1 + 20, drop=drop))
            p._observe_energy_counters(DE._data(pv=7630.0, home=4020.0, exp=3600.0, chg=2472.0,
                                                dis=2394.0, read_at=DE.MID_D2 - 30, drop=drop))
        with patch.object(plugin, "_local_today_str", return_value=DE.D2), \
             patch.object(plugin, "vpp_log") as said:
            p._observe_energy_counters(DE._data(pv=7630.0, home=4020.02, exp=3600.0, chg=2472.0,
                                                dis=2394.0, read_at=DE.MID_D2 + 15, drop=drop))
            with patch("plugin.time.time", return_value=DE.MID_D2 + 30):
                p._check_midnight_impl()
            p._observe_energy_counters(DE._data(pv=7630.0, home=4020.5, exp=3600.5, chg=2472.0,
                                                dis=2394.0, read_at=DE.MID_D2 + 600, drop=drop))
        self.assertEqual(p.store["today_date"], DE.D2)
        return p, M._logged(said)

    def test_a_window_across_midnight_keeps_its_figure_when_both_ends_were_read(self):
        p, said = self._midnight_in_a_window(4.0)           # 10 kWh exported on the old day
        self.assertEqual(p.store["vpp_export_start_kwh"], -6.0)
        self.assertEqual(p._vpp_export_so_far(), 6.5)       # 6 before midnight, 0.5 after
        self.assertIn("6.00 kWh banked", said)

    def test_a_window_with_no_start_reading_stays_unknown_across_midnight(self):
        p, said = self._midnight_in_a_window(None)
        self.assertIsNone(p.store["vpp_export_start_kwh"])
        self.assertIsNone(p._vpp_export_so_far())
        self.assertIn("not known", said)

    def test_a_day_whose_export_was_never_read_does_not_re_base_the_window_on_nought(self):
        p, said = self._midnight_in_a_window(0.0, drop=("gridExportLifetimeKwh",),
                                             unread_start=True)
        self.assertIsNone(p.store["vpp_export_start_kwh"],
                          "the window was re-based on an export total nobody read")
        self.assertIn("not known", said)

    def test_the_page_is_sent_nothing_for_a_figure_not_yet_read(self):
        import test_concurrency as TC
        p = TC._mk_plugin()
        p.data_dir = _tmpdirs.mkdtemp()
        p.latest_inverter_data = {"batterySoc": 61.0}
        p.store.update({key: 0.0 for key in _DAY_KEYS})
        p.store["energy_keys_awaited"] = list(_DAY_KEYS)
        today = p.get_dashboard_data()["today_summary"]
        for name in ("pv_kwh", "import_kwh", "export_kwh", "home_kwh",
                     "battery_charge_kwh", "battery_discharge_kwh", "self_suff"):
            self.assertIsNone(today[name], f"{name} went to the page as a reading")
        json.dumps(today)                                    # still a sendable reply

        q = TC._mk_plugin()
        q.data_dir = _tmpdirs.mkdtemp()
        q.latest_inverter_data = {"batterySoc": 61.0}
        q.store.update({"pv_daily_kwh": 12.5, "grid_import_daily_kwh": 0.0,
                        "grid_export_daily_kwh": 4.0, "home_daily_kwh": 8.25,
                        "battery_charge_daily_kwh": 1.0, "battery_discharge_daily_kwh": 0.75})
        today = q.get_dashboard_data()["today_summary"]
        self.assertEqual((today["pv_kwh"], today["import_kwh"], today["home_kwh"]),
                         (12.5, 0.0, 8.25))
        self.assertEqual(today["self_suff"], 100.0)          # a real nought is still a nought


# ============================================================
# Point 12: two storm checks never apply their results out of order
# ============================================================

class TestPoint12StormChecksNeverCrossOver(unittest.TestCase):
    """The tick's guard stops a second WORKER. Nothing stopped a check called
    directly (the docstring promised the menu one) from running beside the
    worker: the slower of the two then wrote its older answer last."""

    def _plugin(self):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.debug       = False
        p._state_lock = threading.RLock()
        p.pluginPrefs = {"siteLatitude": "51.5", "siteLongitude": "-0.12",
                         "metOfficeRegion": ""}
        p.store       = {"storm_level": "none", "storm_alerted_level": "none"}
        self.applied  = []
        p._apply_storm_result = lambda level, reason: self.applied.append(level)
        return p

    def _feeds(self, answers):
        """A feed whose first read waits to be let go and answers `answers[0]`;
        later reads answer the rest at once. Records when each began."""
        self.first_in, self.let_go = threading.Event(), threading.Event()
        self.reads = []
        lock = threading.Lock()

        def read(*_a, **_k):
            with lock:
                n = len(self.reads)
                self.reads.append(list(self.applied))    # what had been applied by then
            if n == 0:
                self.first_in.set()
                self.assertTrue(self.let_go.wait(5.0))
            return answers[min(n, len(answers) - 1)], "test"
        return read

    def _patched(self, read):
        return (patch.object(plugin, "SITE_LATITUDE", None),
                patch.object(plugin, "SITE_LONGITUDE", None),
                patch.object(plugin, "check_storm_level", read),
                patch.object(plugin, "log"))

    def _two_checks(self, first, second):
        """Start `first` (it blocks in its read), then `second`, then let go."""
        read = self._feeds(["red", "none"])
        a, b, c, d = self._patched(read)
        with a, b, c, d as said:
            first()
            self.assertTrue(self.first_in.wait(5.0))
            t = threading.Thread(target=second, daemon=True)
            t.start()
            t.join(0.3)                      # time for a second read to cross over
            self.let_go.set()
            t.join(5.0)
            self.assertFalse(t.is_alive())
            for w in self.workers:
                w.join(5.0)
        return said

    def test_a_direct_check_beside_the_worker_waits_its_turn(self):
        p = self._plugin()
        self.workers = []

        def worker():
            self.assertTrue(p._start_storm_watch())
            self.workers.append(p._storm_worker)
        self._two_checks(worker, p._check_storm_watch)
        self.assertEqual(self.applied, ["red", "none"],
                         "the older answer was written over the newer one")
        self.assertEqual(self.reads[1], ["red"],
                         "the second check read its feed before the first had finished")

    def test_two_direct_checks_do_not_cross_over_either(self):
        p = self._plugin()
        self.workers = []

        def first():
            t = threading.Thread(target=p._check_storm_watch, daemon=True)
            t.start()
            self.workers.append(t)
        self._two_checks(first, p._check_storm_watch)
        self.assertEqual(self.applied, ["red", "none"])

    def test_a_check_that_never_ends_does_not_hold_the_next_one_for_ever(self):
        p = self._plugin()
        p.STORM_CHECK_WAIT_S = 0.2
        self.workers = []
        read = self._feeds(["red", "none"])
        a, b, c, d = self._patched(read)
        with a, b, c, d as said:
            self.assertTrue(p._start_storm_watch())
            self.assertTrue(self.first_in.wait(5.0))
            started = time.monotonic()
            p._check_storm_watch()                       # gives up, makes no read
            self.assertLess(time.monotonic() - started, 3.0)
            self.assertEqual(len(self.reads), 1)
            self.assertEqual(self.applied, [])
            lines = [str(c.args[0]) for c in said.call_args_list if "[Storm]" in str(c.args[0])]
            self.assertEqual(len(lines), 1, lines)
            self.assertIn("still running", lines[0])
            self.assertTrue(lines[0].isascii())
            self.let_go.set()
            p._storm_worker.join(5.0)
        self.assertEqual(self.applied, ["red"])

    def test_one_check_alone_is_as_it_was_and_leaves_the_way_clear(self):
        p = self._plugin()
        a, b, c, d = self._patched(lambda *_a, **_k: ("amber", "test"))
        with a, b, c, d:
            p._check_storm_watch()
            p._check_storm_watch()
        self.assertEqual(self.applied, ["amber", "amber"])

    def test_a_check_that_raises_leaves_the_way_clear(self):
        p = self._plugin()
        p._apply_storm_result = MagicMock(side_effect=[RuntimeError("boom"), None])
        a, b, c, d = self._patched(lambda *_a, **_k: ("amber", "test"))
        with a, b, c, d:
            with self.assertRaises(RuntimeError):
                p._check_storm_watch()
            p._check_storm_watch()
        self.assertEqual(p._apply_storm_result.call_count, 2)


# ============================================================
# Batch I (audit of batch H). H1: who wrote the error decides how it is read
# ============================================================

class _NotJson:
    """A reply whose body is not JSON: something in front of Octopus answered."""
    ok          = True
    status_code = 200
    text        = "<html>Bad gateway</html>"

    def json(self):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")


class TestBatchIH1WhoWroteTheErrorDecidesHowItIsRead(unittest.TestCase):
    """Three kinds of answer. Octopus with an error code: a fault only when the
    words report one and say nothing of a refusal. Octopus with no code: a refusal
    when the words are a refusal's, else unknown and counted. No answer at all: a
    fault on the way, tried again for as long as the slot is wanted. Batch H read
    the first two the wrong way round for a refusal that said "try again", and
    for any refusal with no code, and asked every hour until the slot had gone.
    The audit of batch I moved one line: words that are a refusal's and a fault's
    together are counted, with or without a code, and no longer believed at once
    (TestAuditD1WordsOfBothKindsAreCountedNotBelieved)."""

    def setUp(self):
        self.api = M._octo()
        self._orig = octopus_api.requests
        octopus_api.requests = MagicMock()
        octopus_api.requests.RequestException = _Dropped
        self.addCleanup(setattr, octopus_api, "requests", self._orig)

    def _book(self, payload, code="EVENT_1"):
        octopus_api.requests.post.side_effect = None
        octopus_api.requests.post.return_value = M._OctoResp(payload)
        return self.api.book_happy_hour_event(code)

    def _book_response(self, response, code="EVENT_1"):
        octopus_api.requests.post.side_effect = None
        octopus_api.requests.post.return_value = response
        return self.api.book_happy_hour_event(code)

    def _book_raising(self, exc, code="EVENT_1"):
        octopus_api.requests.post.side_effect = exc
        return self.api.book_happy_hour_event(code)

    # ---- Octopus answered, with a code ----

    def test_a_coded_refusal_that_also_reports_a_fault_is_given_up_after_three(self):
        """Edited after the audit of batch I (it was
        test_a_coded_refusal_is_a_refusal_whatever_else_it_says, and wanted each
        of these given up on the first reply). Words that are a refusal's and a
        fault's at once are now counted: "Connection closed" reads the same way
        and must not lose the slot on one reply. What batch I was guarding
        against still holds: such a refusal is not asked about for ever, as
        batch H did. It is given up on the third answer."""
        for words in ("This slot is fully booked, please try again with another slot",
                      "The event is full and temporarily unavailable.",
                      "You have reached the maximum number of bookings. Try again next weekend.",
                      "Booking is unavailable: the event has ended."):
            with self.subTest(words=words):
                reply = M._book_reply("OE-4242", words)
                for n in (1, 2):
                    got = self._book(reply, "E-" + words)
                    self.assertFalse(got["ok"])
                    self.assertFalse(got["permanent"], f"given up on reply {n}")
                got = self._book(reply, "E-" + words)
                self.assertFalse(got["ok"])
                self.assertTrue(got["permanent"],
                                "a refusal that said try again was asked for ever")
                self.assertIn("3 times running", got["reason"])

    def test_a_coded_refusal_that_reports_no_fault_is_a_refusal_at_once(self):
        for words in ("This slot is fully booked.",
                      "The event is full.",
                      "You have reached the maximum number of bookings.",
                      "The event has ended."):
            with self.subTest(words=words):
                got = self._book(M._book_reply("OE-4242", words), "E-" + words)
                self.assertFalse(got["ok"])
                self.assertTrue(got["permanent"],
                                "a refusal under a code not seen before was asked again")
                self.assertIn("refused", got["reason"])

    def test_a_coded_error_that_only_reports_a_fault_is_tried_again_and_never_counted(self):
        for words in ("Internal server error.", "Gateway timeout.",
                      "Service temporarily unavailable, please try again later.",
                      "Upstream connection reset."):
            with self.subTest(words=words):
                for attempt in range(1, 6):
                    got = self._book(M._book_reply("KT-CT-9999", words), "E-" + words)
                    self.assertFalse(got["ok"])
                    self.assertFalse(got["permanent"],
                                     f"a passing fault gave the slot up on try {attempt}")

    # ---- Octopus answered, with no code ----

    def test_a_refusal_with_no_code_is_a_refusal_at_once(self):
        """Edited after the audit of batch I: "This slot is fully booked, please
        try again with another slot" is no longer in this list. Its words report
        a fault as well, so it is counted and given up on the third answer
        (TestAuditD1WordsOfBothKindsAreCountedNotBelieved). "This slot is fully
        booked." stands in for it here."""
        for words in ("Event is full",
                      "This slot is fully booked.",
                      "You have already booked the maximum number of slots.",
                      "The Saving Sessions event could not be found."):
            with self.subTest(words=words):
                got = self._book(_uncoded_error(words), "E-" + words)
                self.assertFalse(got["ok"])
                self.assertTrue(got["permanent"],
                                "a refusal with no error code was asked again every hour")
                self.assertIn("refused", got["reason"])

    def test_an_error_with_no_code_and_no_refusal_words_is_counted_and_given_up_at_three(self):
        for words in ("Something went wrong.", "Service temporarily unavailable.", ""):
            with self.subTest(words=words):
                code = "E-" + words
                self.assertFalse(self._book(_uncoded_error(words), code)["permanent"])
                self.assertFalse(self._book(_uncoded_error(words), code)["permanent"])
                third = self._book(_uncoded_error(words), code)
                self.assertTrue(third["permanent"],
                                "an error with no code was asked about for ever")
                self.assertIn("3 times running", third["reason"])

    def test_an_error_with_no_code_is_never_read_as_a_booking(self):
        got = self._book(_uncoded_error("You have already booked this slot."))
        self.assertFalse(got["ok"], "a booking was read out of an error with no code")
        self.assertFalse(got["already"])

    def test_an_errors_entry_that_is_not_a_record_is_read_by_its_words(self):
        self.assertTrue(self._book({"data": None, "errors": ["Event is full"]})["permanent"])
        self.assertFalse(self._book({"data": None, "errors": "Odd."}, "E2")["permanent"])

    # ---- nothing answered ----

    def test_no_answer_at_all_never_gives_the_slot_up(self):
        for attempt in range(1, 8):
            for got in (self._book_raising(_Dropped("connection closed")),
                        self._book_raising(_Dropped("Connection closed by the other end")),
                        self._book_raising(_Dropped("Read timed out. The event has ended.")),
                        self._book_response(M._OctoResp({}, ok=False, status=502)),
                        self._book_response(M._OctoResp({}, ok=False, status=503)),
                        self._book_response(_NotJson())):
                self.assertFalse(got["ok"])
                self.assertFalse(got["permanent"],
                                 f"no answer at all gave the slot up on round {attempt}: "
                                 f"{got['reason']}")

    def test_no_answer_at_all_does_not_count_towards_the_three(self):
        unknown = M._book_reply("OE-9999", "Something we have not seen.")
        self.assertFalse(self._book(unknown)["permanent"])
        for _ in range(3):
            self.assertFalse(self._book_raising(_Dropped("connection closed"))["permanent"])
            self.assertFalse(
                self._book_response(M._OctoResp({}, ok=False, status=503))["permanent"])
            self.assertFalse(self._book_response(_NotJson())["permanent"])
        self.assertFalse(self._book(unknown)["permanent"], "a dropped connection was counted")
        self.assertTrue(self._book(unknown)["permanent"])

    def test_a_coded_and_an_uncoded_unknown_answer_share_the_one_count(self):
        self.assertFalse(self._book(M._book_reply("OE-9999", "Odd."))["permanent"])
        self.assertFalse(self._book(_uncoded_error("Odd."))["permanent"])
        self.assertTrue(self._book(_uncoded_error("Odd."))["permanent"])


# ============================================================
# Batch I, H2: the last event's date and export figure are one record
# ============================================================

class TestBatchIH2TheLastEventIsOneRecord(unittest.TestCase):
    """`lastVppDate` and `lastVppExportKwh` are read as a pair: the optimiser
    script takes the kWh off today's export when the date is today. Batch H moved
    the date on for an event whose export was not known and left the kWh of the
    event before, so the pair described two events."""

    FIRST  = (datetime(2026, 11, 3, 17, 0, tzinfo=timezone.utc),
              datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc))
    SECOND = (datetime(2026, 11, 5, 17, 0, tzinfo=timezone.utc),
              datetime(2026, 11, 5, 18, 0, tzinfo=timezone.utc))

    def setUp(self):
        self.dev = _StateCatcher()

    def _summarise(self, when, export_kwh, pv_w=0):
        tmp  = _tmpdirs.mkdtemp()
        path = os.path.join(tmp, "ev.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for i in range(-2, 63):
                fh.write(json.dumps({"type": "snapshot", "event_elapsed_secs": 60.0 * i,
                                     "pv_w": pv_w, "battery_w": -4000, "grid_w": -4000,
                                     "ems_work_mode": "Remote EMS", "driver": "self"}) + "\n")
            fh.write(json.dumps({"type": "event_ended", "export_kwh": export_kwh}) + "\n")
        p = DE._mk(tmp)
        p.store["vpp_is_daytime"] = False
        p._vpp_event_log_path = lambda ev: path
        p._find_device = lambda type_id: self.dev
        p._send_pushover = MagicMock()
        p._record_vpp_ledger_event = MagicMock()
        with patch.object(plugin, "vpp_log") as said:
            p._summarise_vpp_event({"start_time": when[0], "end_time": when[1],
                                    "duration_hrs": 1.0})
        return p, path, M._logged(said)

    @staticmethod
    def _taken_off_todays_export(written, today):
        """What openmeteo_battery_optimiser.export_excluding_vpp takes off today's
        export: the last event's kWh when its date is today, else nothing."""
        if str(written.get("lastVppDate") or "")[:10] == today:
            return float(written.get("lastVppExportKwh") or 0.0)
        return 0.0

    def test_an_event_with_no_export_figure_leaves_the_pair_on_the_event_before(self):
        self._summarise(self.FIRST, 4.24)
        before = dict(self.dev.written)
        self.assertEqual((before["lastVppDate"][:10], before["lastVppExportKwh"]),
                         ("2026-11-03", 4.24))
        self._summarise(self.SECOND, None)
        self.assertEqual(self.dev.written["lastVppDate"], before["lastVppDate"],
                         "the date moved on to an event whose export is not known")
        self.assertEqual(self.dev.written["lastVppExportKwh"], 4.24)
        self.assertEqual(self._taken_off_todays_export(self.dev.written, "2026-11-05"), 0.0,
                         "the event before's kWh would be taken off today's export")

    def test_the_whole_summary_stays_one_events_record(self):
        _p, first_path, _said = self._summarise(self.FIRST, 4.24, pv_w=1500)
        before = dict(self.dev.written)
        self._summarise(self.SECOND, None)
        self.assertEqual(self.dev.written, before,
                         "part of the summary describes one event and part another")
        self.assertEqual(self.dev.written["lastVppLogPath"], first_path)

    def test_the_event_is_still_in_the_ledger_the_log_and_the_notice(self):
        self._summarise(self.FIRST, 4.24)
        p, _path, said = self._summarise(self.SECOND, None)
        event, export = p._record_vpp_ledger_event.call_args.args[:2]
        self.assertEqual(event["start_time"], self.SECOND[0])
        self.assertIsNone(export)
        self.assertEqual(p._send_pushover.call_count, 1)
        lines = [line for line in said.split(" | ") if "still shows" in line]
        self.assertEqual(len(lines), 1, said)
        self.assertIn("not known", lines[0])
        self.assertTrue(lines[0].isascii())
        self.assertNotIn("=", lines[0])
        self.assertTrue(lines[0].rstrip().endswith("."))

    def test_the_first_event_ever_with_no_figure_writes_no_summary_at_all(self):
        self._summarise(self.SECOND, None)
        self.assertEqual(self.dev.written, {})

    def test_the_next_event_with_a_figure_moves_the_whole_record_on(self):
        self._summarise(self.FIRST, 4.24)
        self._summarise(self.SECOND, None)
        third = (self.SECOND[0] + timedelta(days=1), self.SECOND[1] + timedelta(days=1))
        _p, path, _said = self._summarise(third, 3.5)
        self.assertEqual(self.dev.written["lastVppDate"][:10], "2026-11-06")
        self.assertEqual(self.dev.written["lastVppExportKwh"], 3.5)
        self.assertEqual(self.dev.written["lastVppLogPath"], path)
        self.assertEqual(self._taken_off_todays_export(self.dev.written, "2026-11-06"), 3.5)

    def test_an_event_that_exported_nothing_is_a_figure_and_is_written(self):
        self._summarise(self.FIRST, 4.24)
        self._summarise(self.SECOND, 0.0)
        self.assertEqual(self.dev.written["lastVppDate"][:10], "2026-11-05")
        self.assertEqual(self.dev.written["lastVppExportKwh"], 0.0)


# ============================================================
# Batch I, H3: the day the six daily figures belong to
# ============================================================

_DAY_STATES = ("batteryDailyChargeKwh", "batteryDailyDischargeKwh", "pvDailyKwh",
               "gridDailyImportKwh", "gridDailyExportKwh", "homeDailyKwh")


def _inverter_device(**states):
    dev = _StateCatcher()
    dev.states = dict({"dailyFiguresDate": ""}, **states)
    return dev


class TestBatchIH3TheDayTheDailyFiguresBelongTo(unittest.TestCase):
    """The six daily kWh states are not written while a figure is awaited, so
    after an outage that spans midnight they still hold yesterday's totals. A
    script reading them at 6am took them for today's. `dailyFiguresDate` says
    which London day the six belong to, and moves only with all six."""

    def _update(self, p, dev, data=None):
        p._find_device = lambda type_id: dev
        p._update_inverter_device(data if data is not None else {"batterySoc": 50.0})
        return dev.written

    def test_the_date_goes_out_in_the_same_write_as_all_six_figures(self):
        p   = _then_read(_new_day_unread())
        dev = _inverter_device()
        calls = []
        dev.updateStatesOnServer = lambda states: calls.append({s["key"] for s in states})
        self._update(p, dev)
        self.assertEqual(len(calls), 1)
        self.assertTrue(set(_DAY_STATES) <= calls[0])
        self.assertIn("dailyFiguresDate", calls[0], "the figures went out with no day on them")

    def test_the_date_is_the_london_day_the_figures_are_for(self):
        p = _then_read(_new_day_unread())
        written = self._update(p, _inverter_device())
        self.assertEqual(written["dailyFiguresDate"], DE.D1)
        self.assertEqual(written["pvDailyKwh"], 12.5)

    def test_after_a_midnight_with_no_reading_the_old_date_stays_with_the_old_figures(self):
        dev = _inverter_device()
        dev.written.update({"dailyFiguresDate": "2026-09-03", "gridDailyImportKwh": 31.5,
                            "batteryDailyChargeKwh": 31.5})
        p = _new_day_unread()                    # the new day is DE.D1, nothing read
        written = self._update(p, dev)
        self.assertEqual(written["dailyFiguresDate"], "2026-09-03")
        self.assertEqual(written["gridDailyImportKwh"], 31.5)
        self.assertNotEqual(written["dailyFiguresDate"], DE.D1,
                            "yesterday's totals were dated today")
        _then_read(p)                            # the inverter answers again
        written = self._update(p, dev)
        self.assertEqual(written["dailyFiguresDate"], DE.D1)
        self.assertEqual(written["gridDailyImportKwh"], 1.0)

    def test_five_figures_out_of_six_do_not_move_the_date(self):
        for awaited in _DAY_KEYS:
            with self.subTest(awaited=awaited):
                p = _then_read(_new_day_unread())
                p.store["energy_keys_awaited"] = [awaited]
                written = self._update(p, _inverter_device())
                self.assertNotIn("dailyFiguresDate", written)
                self.assertEqual(len(set(_DAY_STATES) & set(written)), 5)

    def test_the_date_is_the_day_of_the_figures_not_of_the_clock(self):
        p = _then_read(_new_day_unread())        # the figures are for DE.D1
        with patch.object(plugin, "_local_today_str", return_value=DE.D2):
            written = self._update(p, _inverter_device())
        self.assertEqual(written["dailyFiguresDate"], DE.D1,
                         "figures worked out before midnight were dated the new day")

    def test_with_no_day_to_give_the_figures_go_out_undated(self):
        p = _then_read(_new_day_unread())
        p.daily_energy.today_date = None
        p.store["today_date"] = None
        written = self._update(p, _inverter_device())
        self.assertNotIn("dailyFiguresDate", written)
        self.assertEqual(written["pvDailyKwh"], 12.5)

    def test_without_the_daily_energy_object_the_stores_own_day_is_used(self):
        p = _then_read(_new_day_unread())
        p.daily_energy = None
        p.store["today_date"] = DE.D1
        self.assertEqual(self._update(p, _inverter_device())["dailyFiguresDate"], DE.D1)

    def test_a_device_that_has_not_got_the_state_yet_is_not_written_to(self):
        p   = _then_read(_new_day_unread())
        dev = _inverter_device()
        del dev.states["dailyFiguresDate"]       # before deviceStartComm has refreshed it
        written = self._update(p, dev)
        self.assertNotIn("dailyFiguresDate", written)
        self.assertEqual(written["pvDailyKwh"], 12.5)

    def test_the_state_is_declared_on_the_inverter_device_as_text(self):
        import xml.etree.ElementTree as ET
        root = ET.parse(os.path.join(os.path.dirname(os.path.abspath(plugin.__file__)),
                                     "Devices.xml")).getroot()
        inverter = [d for d in root.iter("Device") if d.get("id") == "sigenergyInverter"]
        self.assertEqual(len(inverter), 1)
        states = {s.get("id"): s for s in inverter[0].iter("State")}
        self.assertIn("dailyFiguresDate", states)
        self.assertEqual(states["dailyFiguresDate"].find("ValueType").text.strip(), "String")
        for tag in ("TriggerLabel", "ControlPageLabel"):
            self.assertTrue((states["dailyFiguresDate"].find(tag).text or "").strip(), tag)
        others = [d.get("id") for d in root.iter("Device")
                  if d.get("id") != "sigenergyInverter"
                  and any(s.get("id") == "dailyFiguresDate" for s in d.iter("State"))]
        self.assertEqual(others, [])

    def test_a_device_gets_its_state_list_refreshed_when_it_starts(self):
        """How a device made before this state existed comes to have it."""
        p = DE._mk(_tmpdirs.mkdtemp())
        p._set_device_initial_state = MagicMock()
        old = MagicMock()
        old.id = 4321
        fresh = MagicMock()
        with patch.object(plugin.indigo, "devices", {4321: fresh}):
            p.deviceStartComm(old)
        old.stateListOrDisplayStateIdChanged.assert_called_once_with()
        p._set_device_initial_state.assert_called_once_with(fresh)


# ============================================================
# Batch I, H4: a web thread does not queue for the state lock
# ============================================================

class TestBatchIH4TheExportRefreshDoesNotQueueForTheLock(unittest.TestCase):
    """_start_export_sync_refresh runs on the web server's thread and took the
    state lock with no time limit: the manager holds that lock across its Modbus
    writes, so the request waited them out."""

    def _held_elsewhere(self, p):
        taken, let_go = threading.Event(), threading.Event()

        def _hold():
            with p._state_lock:
                taken.set()
                let_go.wait(20)
        holder = threading.Thread(target=_hold, daemon=True)
        holder.start()
        self.assertTrue(taken.wait(5))
        self.addCleanup(holder.join, 5)
        self.addCleanup(let_go.set)
        return let_go

    def _call(self, fn):
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("got", fn()), daemon=True)
        t.start()
        t.join(5)
        return t, out

    def test_with_the_lock_busy_it_gives_up_and_starts_nothing(self):
        p = TestPoint8TheExportComparisonIsAnsweredFromMemory()._p(cached_age_s=7 * 3600)
        let_go = self._held_elsewhere(p)
        with patch.object(plugin, "DASHBOARD_LOCK_WAIT_S", 0.05):
            t, out = self._call(p._start_export_sync_refresh)
            waited_for_ever = t.is_alive()
        let_go.set()
        t.join(5)
        self.assertFalse(waited_for_ever, "the web thread queued for the state lock")
        self.assertIs(out["got"], False)
        self.assertIsNone(getattr(p, "_export_sync_worker", None))
        self.assertEqual(p.octopus.threads, [])

    def test_the_request_is_still_answered_from_memory(self):
        p = TestPoint8TheExportComparisonIsAnsweredFromMemory()._p(cached_age_s=7 * 3600)
        let_go = self._held_elsewhere(p)
        with patch.object(plugin, "DASHBOARD_LOCK_WAIT_S", 0.05):
            t, out = self._call(p.get_dashboard_export_sync)
            waited_for_ever = t.is_alive()
        let_go.set()
        t.join(5)
        self.assertFalse(waited_for_ever, "the request waited for the state lock")
        self.assertEqual(out["got"]["rows"], [{"date": "old"}])
        self.assertTrue(out["got"]["available"])
        self.assertTrue(out["got"]["refreshing"])
        self.assertIsNone(getattr(p, "_export_sync_worker", None))

    def test_with_the_lock_free_a_refresh_starts_as_before_and_the_lock_is_let_go(self):
        p = TestPoint8TheExportComparisonIsAnsweredFromMemory()._p(cached_age_s=7 * 3600)
        self.assertIs(p._start_export_sync_refresh(), True)
        p._export_sync_worker.join(10)
        self.assertFalse(p._export_sync_worker.is_alive())
        free = []
        t = threading.Thread(target=lambda: free.append(p._state_lock.acquire(timeout=2)))
        t.start()
        t.join(5)
        self.assertEqual(free, [True], "the state lock was left held")

    def test_the_next_request_after_a_busy_lock_can_still_start_one(self):
        p = TestPoint8TheExportComparisonIsAnsweredFromMemory()._p(cached_age_s=7 * 3600)
        let_go = self._held_elsewhere(p)
        with patch.object(plugin, "DASHBOARD_LOCK_WAIT_S", 0.05):
            t, out = self._call(p._start_export_sync_refresh)
        let_go.set()
        t.join(5)
        time.sleep(0.05)
        self.assertIs(p._start_export_sync_refresh(), True,
                      "a busy lock was counted as a refresh started")
        p._export_sync_worker.join(10)


# ============================================================
# Batch I, point 5: four guards the audit's mutation run could remove unnoticed
# ============================================================

class TestBatchIGap1OnlyARunningWindowIsHandedBack(unittest.TestCase):
    """An announced or pre-charging window that Axle mark as opted out has
    nothing to hand back: it takes the ordinary cancel path."""

    START = datetime(2026, 11, 3, 17, 0, tzinfo=timezone.utc)
    END   = datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc)
    NOW   = datetime(2026, 11, 3, 16, 40, tzinfo=timezone.utc)

    def _unstarted(self, state):
        stored = M._event(self.START, self.END)
        p = M._vpp_plugin(_tmpdirs.mkdtemp(), state, stored)
        for name in ("_flux_window_ended", "_vpp_transition", "_end_vpp_export",
                     "_summarise_vpp_event"):
            setattr(p, name, MagicMock())
        p.modbus.connected = True
        p.axle.get_next_event.return_value = None
        p.axle.last_error     = None
        p.axle.last_opted_out = (self.START, self.END)
        with M._Frozen(self.NOW), patch.object(plugin, "vpp_log") as said:
            p._poll_vpp()
        return p, M._logged(said)

    def test_an_unstarted_window_marked_opted_out_is_cancelled_not_handed_back(self):
        for state in (plugin.VPP_ANNOUNCED, plugin.VPP_PRE_CHARGING):
            with self.subTest(state=state):
                p, said = self._unstarted(state)
                p._end_vpp_export.assert_not_called()
                p.modbus.set_self_consumption.assert_not_called()
                self.assertNotIn("handed back", said)
                self.assertNotIn("that is running", said)
                self.assertIn("before its window opened", said)
                p._restore_discharge_cutoff.assert_called_once()
                p._vpp_transition.assert_called_once_with(plugin.VPP_IDLE)
                self.assertIsNone(p.store["vpp_event"])
                self.assertFalse(p.store["vpp_active"])

    def test_with_nothing_stored_an_opted_out_mark_does_nothing(self):
        p = M._vpp_plugin(_tmpdirs.mkdtemp(), plugin.VPP_IDLE, None)
        p._end_vpp_export = MagicMock()
        p.axle.last_opted_out = (self.START, self.END)
        with M._Frozen(self.NOW):
            self.assertFalse(p._stand_down_opted_out_window())
        p._end_vpp_export.assert_not_called()


class _SolarReadAtMidnight:
    """A daily-energy object that says the solar figure is sound."""

    today_date = DE.D1

    def today(self, date_str=None):
        return {"sources": {"pv": "midnight"}, "values": {"pv": 6.0}, "partial": False}


class TestBatchIGap2NoSolarFigureMeansNoTrackingFactor(unittest.TestCase):
    """The tracking factor scales the rest of today's forecast by measured over
    forecast. With no solar figure for today the sums behind it are not today's,
    whatever the day's own partial flag says."""

    def _track(self, pv_store_value, awaited=()):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.daily_energy = _SolarReadAtMidnight()
        p.latest_inverter_data = {}
        p._record_pv_tracking_hour = MagicMock()
        p._forecast_kwh_between    = MagicMock(return_value=0.0)
        p._pv_unclipped            = MagicMock(return_value=True)
        p.store.update({"pv_track_date": DE.D1, "pv_track_actual_kwh": 6.0,
                        "pv_track_hour_keys": "start",       # sums made on 5.152.0's keys
                        "pv_track_forecast_kwh": 10.0, "pv_track_last_epoch": 0.0,
                        "pv_track_last_pv_kwh": None, "pv_track_clipped_min": 0.0,
                        "energy_day_partial": False,
                        "energy_keys_awaited": list(awaited),
                        "pv_daily_kwh": pv_store_value})
        with patch.object(plugin, "_local_today_str", return_value=DE.D1):
            p._update_pv_tracking()
        return p.store["pv_track_factor"], p.store["pv_track_ratio"]

    def test_the_sums_give_a_factor_when_the_solar_figure_is_known(self):
        factor, ratio = self._track(6.0)
        self.assertIsNotNone(ratio, "the fixture gives no factor at all, so it proves nothing")
        self.assertNotEqual(factor, 1.0)

    def test_a_solar_figure_that_is_not_known_gives_no_factor(self):
        for value, awaited in ((None, ()), ("n/a", ()), (0.0, ("pv_daily_kwh",))):
            with self.subTest(value=value, awaited=awaited):
                factor, ratio = self._track(value, awaited)
                self.assertEqual(factor, 1.0, "the forecast was scaled on sums with no "
                                              "solar figure behind them")
                self.assertIsNone(ratio)


class TestBatchIGap3TheFreeHourIsAnchoredOnAReading(unittest.TestCase):
    """The free kWh are the import counter now less the counter at entry. With no
    import reading yet today the store holds a place-holder 0.0, and an anchor
    taken from it would credit the whole day's import to the free hour."""

    def _enter(self, p):
        from battery_manager import Decision
        p.pluginPrefs["inverterMaxKw"] = "10.0"
        p.debug = False
        p.modbus.connected = True
        p.modbus.force_charge.return_value      = True
        p.modbus.set_charge_cutoff.return_value = True
        p.latest_inverter_data = {"batterySoc": 60.0}
        p.store.update({"import_active": False, "export_active": False,
                        "happy_hour_import_active": False, "happy_hour_anchor_kwh": 7.7,
                        "import_target_soc": 0.0, "import_scheduled_time": None})
        for name in ("_set_import_cutoff", "_trigger_event", "_note_happy_hour_span"):
            setattr(p, name, MagicMock())
        p._happy_hour_window = MagicMock(return_value=None)
        with patch.object(plugin, "log"):
            p._act_on_decision(Decision(action=plugin.ACTION_HAPPY_HOUR_IMPORT,
                                        reason="free hour", target_soc_pct=95.0,
                                        power_watts=10000))
        self.assertTrue(p.store["happy_hour_import_active"], "the import never started")
        return p.store["happy_hour_anchor_kwh"]

    def test_with_no_import_reading_today_there_is_no_anchor(self):
        p = _new_day_unread()
        self.assertEqual(p.store["grid_import_daily_kwh"], 0.0)       # the place-holder
        self.assertIsNone(self._enter(p), "the free hour was anchored on a place-holder 0")

    def test_an_import_figure_that_cannot_be_read_gives_no_anchor(self):
        p = _then_read(_new_day_unread())
        p.store["grid_import_daily_kwh"] = "n/a"
        self.assertIsNone(self._enter(p))

    def test_with_a_reading_the_anchor_is_that_reading(self):
        p = _then_read(_new_day_unread())
        self.assertEqual(self._enter(p), 1.0)


class TestBatchIGap4ADayWithAFigureNobodyReadIsUnfinished(unittest.TestCase):
    """_energy_day_totals for a finished day. The anchors mark a day partial only
    for a figure first read late; a figure never read at all has no anchor, is
    not "late", and the anchors call the day whole. The record must not."""

    def _day(self, unknown, drop_from_anchor):
        from daily_energy import DailyEnergy, KEYS
        p  = DE._mk(_tmpdirs.mkdtemp())
        de = p.daily_energy = DailyEnergy()
        start = {k: 100.0 for k in KEYS if k not in drop_from_anchor}
        end   = {k: 110.0 for k in KEYS}
        de.today_date = DE.D2
        de.anchors[DE.D1] = {"values": start, "sources": {k: "midnight" for k in start},
                             "soc_pct": 50.0, "captured_at": DE.MID_D1, "provisional": False}
        de.anchors[DE.D2] = {"values": end, "sources": {k: "midnight" for k in end},
                             "soc_pct": 50.0, "captured_at": DE.MID_D1 + 86400,
                             "provisional": False}
        p.store["energy_yesterday_projection"] = {
            "date": DE.D1, "pv": 10.0, "gridImport": 10.0, "gridExport": 0.0, "home": 10.0,
            "batteryCharge": 10.0, "batteryDischarge": 10.0, "balance": 0.0,
            "partial": True, "sources": {}, "unknown": list(unknown)}
        return de.completed(DE.D1), p._energy_day_totals(DE.D1)

    def test_the_anchors_alone_call_such_a_day_whole(self):
        """Why the record's own check is needed: this is what completed() says."""
        completed, _totals = self._day(["gridExport"], ("gridExport",))
        self.assertIsNone(completed["values"]["gridExport"])
        self.assertFalse(completed["partial"])

    def test_the_record_marks_it_unfinished_and_names_the_figure(self):
        _completed, totals = self._day(["gridExport"], ("gridExport",))
        self.assertEqual(totals["unknown"], ["gridExport"])
        self.assertTrue(totals["partial"], "a day with a figure nobody read was recorded "
                                           "as a whole day")

    def test_a_figure_the_anchors_settle_after_all_leaves_the_day_whole(self):
        _completed, totals = self._day(["gridExport"], ())
        self.assertEqual(totals["unknown"], [])
        self.assertEqual(totals["gridExport"], 10.0)
        self.assertFalse(totals["partial"])



# ============================================================
# Audit of batch I. D1: a fault that also reads as a refusal is counted
# ============================================================

class TestAuditD1WordsOfBothKindsAreCountedNotBelieved(unittest.TestCase):
    """An answer Octopus wrote whose words read as a refusal AND as a passing fault
    ("Connection closed", "fully booked, please try again") is neither believed at
    first sight nor asked about for ever: it counts towards the three answers that
    give a slot up. Batch I refused every such answer on sight, so an `errors`
    entry reading "Connection closed." gave a Sunday's free hour up at once and
    was remembered as refused. A refusal code Octopus is known to give, and words
    that are only a refusal's, are still believed at once."""

    def setUp(self):
        self.api = M._octo()
        self._orig = octopus_api.requests
        octopus_api.requests = MagicMock()
        octopus_api.requests.RequestException = _Dropped
        self.addCleanup(setattr, octopus_api, "requests", self._orig)

    def _book(self, payload, code="EVENT_1"):
        octopus_api.requests.post.side_effect = None
        octopus_api.requests.post.return_value = M._OctoResp(payload)
        return self.api.book_happy_hour_event(code)

    def _three_replies(self, payload, slot):
        """The same answer three times running for one slot."""
        return [self._book(payload, slot) for _ in range(3)]

    def _assert_given_up_on_the_third_only(self, payload, slot):
        first, second, third = self._three_replies(payload, slot)
        for n, got in ((1, first), (2, second)):
            self.assertFalse(got["ok"])
            self.assertFalse(got["permanent"],
                             f"the slot was given up on reply {n}: {got['reason']}")
        self.assertFalse(third["ok"])
        self.assertTrue(third["permanent"], "the same answer three times was asked again")
        self.assertIn("3 times running", third["reason"])

    # ---- the three examples from the audit ----

    def test_connection_closed_with_no_code_is_not_given_up_on_the_first_reply(self):
        self._assert_given_up_on_the_third_only(_uncoded_error("Connection closed."), "E-1")

    def test_the_request_ended_with_no_code_is_not_given_up_on_the_first_reply(self):
        self._assert_given_up_on_the_third_only(_uncoded_error("The request ended"), "E-2")

    def test_a_coded_server_error_that_says_closed_is_not_given_up_on_the_first_reply(self):
        self._assert_given_up_on_the_third_only(
            M._book_reply("KT-CT-9999",
                          "Internal server error: connection closed by another service"),
            "E-3")

    def test_fully_booked_please_try_again_under_an_unseen_code_goes_on_the_third(self):
        self._assert_given_up_on_the_third_only(
            M._book_reply("OE-4242",
                          "This slot is fully booked, please try again with another slot"),
            "E-4")

    # ---- what is still believed at once ----

    def test_event_is_full_with_no_code_is_still_a_refusal_at_once(self):
        got = self._book(_uncoded_error("Event is full"))
        self.assertTrue(got["permanent"])
        self.assertIn("refused", got["reason"])

    def test_a_known_refusal_code_is_still_a_refusal_at_once(self):
        got = self._book(M._book_reply("OE-1305",
                                       "The Saving Sessions event could not be found."))
        self.assertTrue(got["permanent"])
        self.assertIn("refused", got["reason"])

    def test_a_known_refusal_code_is_believed_whatever_fault_its_words_report(self):
        for code, words in (
                ("OE-1305", "The event could not be found. Please try again later."),
                ("OE-1308", "Account ineligible: the connection to the meter was closed."),
                ("OE-1308", "Internal server error.")):
            with self.subTest(code=code, words=words):
                got = self._book(M._book_reply(code, words), code + words)
                self.assertTrue(got["permanent"],
                                "a refusal code Octopus is known to give was asked again")

    def test_words_that_are_only_a_refusals_are_believed_under_any_code_or_none(self):
        for words in ("This event is full.", "The event has ended.", "This event has closed.",
                      "You have already booked the maximum number of slots.",
                      "You cannot book any other slot this weekend."):
            for payload in (M._book_reply("OE-7777", words), _uncoded_error(words)):
                with self.subTest(words=words, coded="extensions" in payload["errors"][0]):
                    self.assertTrue(self._book(payload, "E-" + words)["permanent"])

    # ---- the coverage two batch I rewrites dropped ----

    def test_transport_wording_in_an_entry_with_no_code_is_not_a_refusal_on_sight(self):
        """Batch H pinned this as "never a refusal", batch I rewrote the test to
        feed the words in from the transport, and nothing was left that fed them
        in as an `errors` entry. Such an entry is an answer, so it is counted."""
        for words in ("upstream connect error: connection closed before headers",
                      "Connection closed.",
                      "Connection closed by the other end",
                      "The request ended before a reply was read.",
                      "The request was closed.",
                      "Gateway timeout: no other service answered."):
            with self.subTest(words=words):
                self._assert_given_up_on_the_third_only(_uncoded_error(words), "E-" + words)

    def test_closed_ended_or_other_inside_a_coded_fault_is_not_a_refusal_on_sight(self):
        """The three coded examples batch H pinned and batch I took the words
        "closed", "ended" and "other" out of."""
        for words in ("Internal server error: connection closed by another service.",
                      "Gateway timeout. The request ended.",
                      "Service temporarily unavailable, the connection was closed.",
                      "Upstream connection reset by the other end."):
            with self.subTest(words=words):
                self._assert_given_up_on_the_third_only(
                    M._book_reply("KT-CT-9999", words), "E-" + words)

    # ---- the rest of the rule, as batch I left it ----

    def test_a_coded_error_that_reports_only_a_fault_is_still_never_counted(self):
        for attempt in range(1, 6):
            got = self._book(M._book_reply("KT-CT-9999", "Internal server error."))
            self.assertFalse(got["permanent"], f"a passing fault gave up on try {attempt}")

    def test_no_answer_at_all_is_still_never_counted_between_two_mixed_answers(self):
        mixed = _uncoded_error("Connection closed.")
        self.assertFalse(self._book(mixed)["permanent"])
        self.assertFalse(self._book(mixed)["permanent"])
        for _ in range(4):
            octopus_api.requests.post.side_effect = _Dropped("Connection closed.")
            self.assertFalse(self.api.book_happy_hour_event("EVENT_1")["permanent"])
            self.assertFalse(self._book_http(503)["permanent"])
        self.assertTrue(self._book(mixed)["permanent"])

    def _book_http(self, status, code="EVENT_1"):
        octopus_api.requests.post.side_effect = None
        octopus_api.requests.post.return_value = M._OctoResp({}, ok=False, status=status)
        return self.api.book_happy_hour_event(code)

    def test_a_mixed_and_an_unknown_answer_share_the_one_count(self):
        self.assertFalse(self._book(M._book_reply("OE-9999", "Odd."))["permanent"])
        self.assertFalse(self._book(_uncoded_error("Connection closed."))["permanent"])
        self.assertTrue(self._book(_uncoded_error("Connection closed."))["permanent"])

    def test_a_booking_made_after_two_mixed_answers_starts_the_count_again(self):
        mixed = _uncoded_error("Connection closed.")
        self.assertFalse(self._book(mixed)["permanent"])
        self.assertFalse(self._book(mixed)["permanent"])
        booked = {"data": {"bookSavingSessionsWeekendHappyHourEvent":
                           {"bookedEvent": {"eventId": 7, "eventType": "HAPPY_HOUR"}}}}
        self.assertTrue(self._book(booked)["ok"])
        self.assertFalse(self._book(mixed)["permanent"], "the count was not started again")

    def test_the_reason_for_a_mixed_answer_says_why_it_is_asked_again(self):
        got = self._book(_uncoded_error("Connection closed."))
        self.assertIn("Connection closed.", got["reason"])
        self.assertIn("no error code", got["reason"])
        self.assertNotIn("refused", got["reason"])
        self.assertNotIn("=", got["reason"])


# ============================================================
# Audit of batch I. D2: the day on the six figures at the first poll after midnight
# ============================================================

from contextlib import contextmanager          # noqa: E402

_SIX_STORE = ("battery_charge_daily_kwh", "battery_discharge_daily_kwh", "pv_daily_kwh",
              "grid_import_daily_kwh", "grid_export_daily_kwh", "home_daily_kwh")
_ENERGY_VARIABLES = ("sigen_today_pv_kwh", "sigen_today_import_kwh", "sigen_today_export_kwh",
                     "sigen_today_home_kwh", "sigen_today_self_suff_pct")
_RECORD_FIELDS = ("date", "pv_kwh", "grid_import_kwh", "grid_export_kwh", "home_kwh",
                  "battery_charge_kwh", "battery_discharge_kwh", "energy_balance_kwh",
                  "energy_partial", "energy_unknown", "energy_sources")
_ROW_FIELDS = ("slot_start", "slot_end", "pv_kwh", "home_kwh", "grid_import_kwh",
               "grid_export_kwh", "battery_charge_kwh", "battery_discharge_kwh")


@contextmanager
def _clock(epoch, day):
    """The plugin's clocks held at one moment of the night of DE.D1 to DE.D2."""
    wall = datetime(2026, 9, 4) + timedelta(seconds=epoch - DE.MID_D1)
    with patch.object(plugin, "_local_today_str", return_value=day), \
            patch.object(plugin, "_london_wall_clock", return_value=wall), \
            patch("plugin.time.time", return_value=float(epoch)):
        yield


class _MidnightRun:
    """One plugin taken across the midnight between DE.D1 and DE.D2 on a fixed
    clock, in the order the plugin itself works: a poll feeds the counters and
    then writes the inverter device; the midnight task follows the first poll of
    the new day. Everything written is kept: the device's states, the Indigo
    variables, the daily record and the half-hourly rows."""

    def __init__(self, drop=()):
        self.drop = tuple(drop)
        self.p = p = DE._mk(_tmpdirs.mkdtemp())
        self.dev = _inverter_device()
        other = MagicMock()
        p._find_device = lambda type_id: self.dev if type_id == "sigenergyInverter" else other
        p.latest_inverter_data = {"batterySoc": 80.0}
        p._init_timeseries_db()
        p._sigenergy_folder_id = lambda: 1
        p._write_cost_variables = MagicMock()
        p._write_energy_summary_variables = (
            lambda: plugin.Plugin._write_energy_summary_variables(p))
        self.variables = []                       # every write, in order
        self.steps = []                           # what stood after each step

    def _var(self, owner, name, folder_id, value, **kw):
        if name in _ENERGY_VARIABLES:
            self.variables.append((name, value))

    def _after(self, label):
        p = self.p
        self.steps.append({
            "step":    label,
            "states":  {k: self.dev.written.get(k) for k in _DAY_STATES + ("dailyFiguresDate",)},
            "store":   {k: p.store.get(k) for k in _SIX_STORE},
            "known":   {k: p._day_kwh(k) for k in _SIX_STORE},
            "awaited": list(p.store.get("energy_keys_awaited") or ()),
            "partial": bool(p.store.get("energy_day_partial")),
        })
        return self.steps[-1]

    def poll(self, label, at, day, **readings):
        data = DE._data(read_at=at, drop=self.drop, **readings)
        with _clock(at, day), patch.object(plugin, "_write_var", side_effect=self._var):
            self.p._observe_energy_counters(data)
            self.p._update_inverter_device(data)
        return self._after(label)

    def half_hour(self, at, day):
        with _clock(at, day):
            self.p._log_halfhourly_to_db_impl()

    def midnight_task(self, label, at, day):
        with _clock(at, day), patch.object(plugin, "_write_var", side_effect=self._var):
            ran = self.p._check_midnight_impl()
        return ran, self._after(label)

    def record(self, day):
        with open(os.path.join(self.p.data_dir, "daily_history.json"), encoding="utf-8") as fh:
            rec = {r["date"]: r for r in json.load(fh)}[day]
        return {k: rec.get(k) for k in _RECORD_FIELDS}

    def rows(self):
        con = sqlite3.connect(os.path.join(self.p.data_dir, "energy_timeseries.db"))
        try:
            con.row_factory = sqlite3.Row
            return [{k: r[k] for k in _ROW_FIELDS}
                    for r in con.execute("SELECT * FROM halfhourly ORDER BY id")]
        finally:
            con.close()

    def everything(self):
        return {"steps": self.steps, "variables": [list(v) for v in self.variables],
                "record": self.record(DE.D1), "rows": self.rows()}


_END_OF_D1 = dict(pv=7630.0, home=4020.5, imp=62.5, exp=3600.0, chg=2472.0, dis=2394.25)


def _ordinary_midnight():
    """A night on which every one of the six figures is known at every poll."""
    run = _MidnightRun()
    run.poll("first poll of the old day", DE.MID_D1 + 20, DE.D1)
    run.poll("a quarter to midnight", DE.MID_D2 - 900, DE.D1,
             **dict(_END_OF_D1, home=4020.0, dis=2394.0))
    run.half_hour(DE.MID_D2 - 900, DE.D1)                       # the anchors are seeded
    run.poll("half a minute before midnight", DE.MID_D2 - 30, DE.D1, **_END_OF_D1)
    run.poll("first poll of the new day", DE.MID_D2 + 15, DE.D2,
             **dict(_END_OF_D1, home=4020.52))
    ran, _ = run.midnight_task("the midnight task", DE.MID_D2 + 30, DE.D2)
    assert ran, "the midnight task did not run"
    run.poll("the poll after the midnight task", DE.MID_D2 + 45, DE.D2,
             **dict(_END_OF_D1, home=4020.6))
    run.poll("half past midnight", DE.MID_D2 + 1800, DE.D2,
             **dict(_END_OF_D1, home=4021.0, imp=63.0))
    run.half_hour(DE.MID_D2 + 1800, DE.D2)
    return run


def _midnight_with_one_figure_unread(state, store_key, lifetime_key, daily_arg):
    """The audit's reproduction, for the battery's charge or discharge figure:
    the plant has no lifetime counter for it, so the figure comes from the
    inverter's own daily counter, which is in the data only on the cycle that
    read it, and the first poll after midnight is not such a cycle."""
    run = _MidnightRun(drop=(lifetime_key,))
    run.poll("first poll of the old day", DE.MID_D1 + 20, DE.D1, **{daily_arg: 0.0})
    run.poll("half a minute before midnight", DE.MID_D2 - 30, DE.D1,
             **dict(_END_OF_D1, **{daily_arg: 6.4}))
    return run


class TestAuditD2TheDateDoesNotMoveAheadOfAFigure(unittest.TestCase):
    """`dailyFiguresDate` tells a reader which London day all six daily figures
    belong to. On the first poll after midnight a figure with no value for the
    new day yet kept yesterday's total and was not marked awaited, so all six
    went out and the date moved to the new day beside yesterday's figure; the
    midnight task then marked the figure awaited, it was never written again,
    and the wrong pairing stayed."""

    CASES = (("batteryDailyChargeKwh", "battery_charge_daily_kwh",
              "batteryChargeLifetimeKwh", "daily_chg"),
             ("batteryDailyDischargeKwh", "battery_discharge_daily_kwh",
              "batteryDischargeLifetimeKwh", "daily_dis"))

    def test_the_old_day_reads_as_one_whole_day_before_midnight(self):
        for case in self.CASES:
            with self.subTest(state=case[0]):
                run = _midnight_with_one_figure_unread(*case)
                last = run.steps[-1]
                self.assertEqual(last["states"]["dailyFiguresDate"], DE.D1)
                self.assertEqual(last["states"][case[0]], 6.4)
                self.assertEqual(last["awaited"], [])

    def test_the_first_poll_after_midnight_leaves_the_date_on_the_old_day(self):
        for state, store_key, lifetime_key, daily_arg in self.CASES:
            with self.subTest(state=state):
                run = _midnight_with_one_figure_unread(state, store_key, lifetime_key, daily_arg)
                got = run.poll("first poll of the new day", DE.MID_D2 + 15, DE.D2,
                               **dict(_END_OF_D1, home=4020.52))
                self.assertEqual(got["states"][state], 6.4, "the fixture: yesterday's total")
                self.assertEqual(got["states"]["dailyFiguresDate"], DE.D1,
                                 "the new day's date went out beside yesterday's figure")
                self.assertIn(store_key, got["awaited"])
                self.assertIsNone(got["known"][store_key],
                                  "yesterday's total was still read as today's figure")
                self.assertTrue(got["partial"])

    def test_the_midnight_task_and_the_polls_after_it_leave_it_so(self):
        for state, store_key, lifetime_key, daily_arg in self.CASES:
            with self.subTest(state=state):
                run = _midnight_with_one_figure_unread(state, store_key, lifetime_key, daily_arg)
                run.poll("first poll of the new day", DE.MID_D2 + 15, DE.D2,
                         **dict(_END_OF_D1, home=4020.52))
                ran, after_task = run.midnight_task("the midnight task", DE.MID_D2 + 30, DE.D2)
                self.assertTrue(ran)
                later = run.poll("the poll after the midnight task", DE.MID_D2 + 45, DE.D2,
                                 **dict(_END_OF_D1, home=4020.6))
                for got in (after_task, later):
                    self.assertIn(store_key, got["awaited"], got["step"])
                    self.assertIsNone(got["known"][store_key], got["step"])
                    self.assertEqual(got["states"]["dailyFiguresDate"], DE.D1, got["step"])
                    self.assertEqual(got["states"][state], 6.4, got["step"])

    def test_the_date_moves_once_the_figure_has_been_read_for_the_new_day(self):
        for state, store_key, lifetime_key, daily_arg in self.CASES:
            with self.subTest(state=state):
                run = _midnight_with_one_figure_unread(state, store_key, lifetime_key, daily_arg)
                run.poll("first poll of the new day", DE.MID_D2 + 15, DE.D2,
                         **dict(_END_OF_D1, home=4020.52))
                run.midnight_task("the midnight task", DE.MID_D2 + 30, DE.D2)
                got = run.poll("the cycle that reads the daily counter", DE.MID_D2 + 300,
                               DE.D2, **dict(_END_OF_D1, home=4020.7, **{daily_arg: 0.2}))
                self.assertEqual(got["awaited"], [])
                self.assertEqual(got["states"][state], 0.2)
                self.assertEqual(got["states"]["dailyFiguresDate"], DE.D2)
                # ...and a later cycle that does not read that counter leaves
                # the figure standing: only the poll that crosses midnight
                # starts the six again.
                got = run.poll("a cycle that does not read it", DE.MID_D2 + 360, DE.D2,
                               **dict(_END_OF_D1, home=4020.8))
                self.assertEqual(got["awaited"], [])
                self.assertEqual(got["known"][store_key], 0.2)
                self.assertEqual(got["states"][state], 0.2)
                self.assertEqual(got["states"]["dailyFiguresDate"], DE.D2)

    def test_the_date_never_stands_beside_a_figure_of_another_day(self):
        """The rule itself, at every step of the night: when the date says the
        new day, each of the six states holds what the store knows for it."""
        for state, store_key, lifetime_key, daily_arg in self.CASES:
            with self.subTest(state=state):
                run = _midnight_with_one_figure_unread(state, store_key, lifetime_key, daily_arg)
                run.poll("first poll of the new day", DE.MID_D2 + 15, DE.D2,
                         **dict(_END_OF_D1, home=4020.52))
                run.midnight_task("the midnight task", DE.MID_D2 + 30, DE.D2)
                run.poll("the poll after the midnight task", DE.MID_D2 + 45, DE.D2,
                         **dict(_END_OF_D1, home=4020.6))
                run.poll("the cycle that reads the daily counter", DE.MID_D2 + 300, DE.D2,
                         **dict(_END_OF_D1, home=4020.7, **{daily_arg: 0.2}))
                seen_new_day = False
                for got in run.steps:
                    if got["states"]["dailyFiguresDate"] != DE.D2:
                        continue
                    seen_new_day = True
                    for st, key in zip(_DAY_STATES, _SIX_STORE):
                        self.assertIsNotNone(got["known"][key], f"{got['step']}: {key}")
                        self.assertEqual(got["states"][st], round(got["known"][key], 2),
                                         f"{got['step']}: {st} is not the new day's figure")
                self.assertTrue(seen_new_day, "the date never reached the new day at all")

    def test_the_day_that_ended_is_recorded_with_its_own_total(self):
        """The figure is started again for the new day; the old day's record
        still carries what the old day ended on."""
        for state, store_key, lifetime_key, daily_arg in self.CASES:
            with self.subTest(state=state):
                run = _midnight_with_one_figure_unread(state, store_key, lifetime_key, daily_arg)
                run.poll("first poll of the new day", DE.MID_D2 + 15, DE.D2,
                         **dict(_END_OF_D1, home=4020.52))
                run.midnight_task("the midnight task", DE.MID_D2 + 30, DE.D2)
                record = run.record(DE.D1)
                field = "battery_charge_kwh" if daily_arg == "daily_chg" else "battery_discharge_kwh"
                self.assertEqual(record[field], 6.4)
                self.assertEqual(record["energy_unknown"], [])
                self.assertEqual(record["pv_kwh"], 30.0)


def _whole_step(label, day, chg, dis, pv, imp, exp, home):
    """A step of a night on which all six figures are known: the device's states,
    the store and what the store's reader gives all carry the same six numbers,
    under `day`, and nothing is awaited."""
    six = (chg, dis, pv, imp, exp, home)
    return {"step":    label,
            "states":  dict(zip(_DAY_STATES, six), dailyFiguresDate=day),
            "store":   dict(zip(_SIX_STORE, six)),
            "known":   dict(zip(_SIX_STORE, six)),
            "awaited": [],
            "partial": False}


# What commit b36f53e wrote for _ordinary_midnight(), step by step.
_HEAD_FIRST_POLL_STATES = dict(zip(_DAY_STATES, (0.0,) * 6), dailyFiguresDate=DE.D2)
_HEAD_ORDINARY_MIDNIGHT = {
    "steps": [
        #            step                              day    chg  dis   pv    imp  exp   home
        _whole_step("first poll of the old day",        DE.D1, 0.0, 0.0,  0.0,  0.0, 0.0,  0.0),
        _whole_step("a quarter to midnight",            DE.D1, 2.0, 4.0,  30.0, 5.5, 10.0, 20.0),
        _whole_step("half a minute before midnight",    DE.D1, 2.0, 4.25, 30.0, 5.5, 10.0, 20.5),
        _whole_step("first poll of the new day",        DE.D2, 0.0, 0.0,  0.0,  0.0, 0.0,  0.0),
        _whole_step("the midnight task",                DE.D2, 0.0, 0.0,  0.0,  0.0, 0.0,  0.0),
        _whole_step("the poll after the midnight task", DE.D2, 0.0, 0.0,  0.0,  0.0, 0.0,  0.08),
        _whole_step("half past midnight",               DE.D2, 0.0, 0.0,  0.0,  0.5, 0.0,  0.48),
    ],
    # The midnight task writes the variables twice, and by then both are the new day's.
    "variables": [["sigen_today_pv_kwh", "0.0"], ["sigen_today_import_kwh", "0.0"],
                  ["sigen_today_export_kwh", "0.0"], ["sigen_today_home_kwh", "0.0"],
                  ["sigen_today_self_suff_pct", "100.0"]] * 2,
    "record": {"date": DE.D1, "pv_kwh": 30.0, "grid_import_kwh": 5.5, "grid_export_kwh": 10.0,
               "home_kwh": 20.52, "battery_charge_kwh": 2.0, "battery_discharge_kwh": 4.25,
               "energy_balance_kwh": 7.23, "energy_partial": False, "energy_unknown": [],
               "energy_sources": {k: "midnight" for k in (
                   "pv", "home", "gridImport", "gridExport", "batteryCharge",
                   "batteryDischarge")}},
    "rows": [
        {"slot_start": "2026-09-04T23:45:00", "slot_end": "2026-09-05T00:00:30",
         "pv_kwh": 0.0, "home_kwh": 0.52, "grid_import_kwh": 0.0, "grid_export_kwh": 0.0,
         "battery_charge_kwh": 0.0, "battery_discharge_kwh": 0.25},
        {"slot_start": "2026-09-05T00:00:30", "slot_end": "2026-09-05T00:30:00",
         "pv_kwh": 0.0, "home_kwh": 0.48, "grid_import_kwh": 0.5, "grid_export_kwh": 0.0,
         "battery_charge_kwh": 0.0, "battery_discharge_kwh": 0.0},
    ],
}


class TestAuditD2AnOrdinaryMidnightIsAsItWas(unittest.TestCase):
    """With all six figures known at every poll, the night comes out exactly as
    it did before the change: the figures below are what commit b36f53e gives
    for this same run (taken from an export of that commit, 06-12-2026)."""

    @classmethod
    def setUpClass(cls):
        cls.got = _ordinary_midnight().everything()

    def _step(self, label):
        return [s for s in self.got["steps"] if s["step"] == label][0]

    def test_the_first_poll_of_the_new_day_writes_all_six_and_the_new_date(self):
        got = self._step("first poll of the new day")
        self.assertEqual(got["states"], _HEAD_FIRST_POLL_STATES)
        self.assertEqual(got["awaited"], [])
        self.assertFalse(got["partial"])

    def test_every_step_of_the_night_is_as_it_was(self):
        self.assertEqual(self.got["steps"], _HEAD_ORDINARY_MIDNIGHT["steps"])

    def test_the_variables_are_as_they_were(self):
        self.assertEqual(self.got["variables"], _HEAD_ORDINARY_MIDNIGHT["variables"])

    def test_the_daily_record_is_as_it_was(self):
        self.assertEqual(self.got["record"], _HEAD_ORDINARY_MIDNIGHT["record"])

    def test_the_half_hourly_record_is_as_it_was(self):
        self.assertEqual(self.got["rows"], _HEAD_ORDINARY_MIDNIGHT["rows"])


if __name__ == "__main__":
    unittest.main()
