#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_review_2026_12_06_money.py
# Description: Pins batch E of the 06-12-2026 deep review: Octopus, Axle and money.
#              Findings 38, 39, 48-53, 55-60, 62-64, 71, 74, 75, 110-116 and 126.
#              No network anywhere: every reply is a stub or a shape already used by
#              the repo's own tests, and every meter, account and site id is made up.
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.0

import base64
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))

import test_plugin_daily_energy as DE          # noqa: E402  (the repo's own plugin factory; it stubs indigo)
import plugin                                  # noqa: E402
import storm_watch                             # noqa: E402
import axle_account as AA                      # noqa: E402
import axle_api                                # noqa: E402
import axle_email as AE                        # noqa: E402
import economics                               # noqa: E402
import house_energy_cost as HC                 # noqa: E402
import london_time                             # noqa: E402
import openmeteo_forecast as OM                # noqa: E402
import octopus_api                             # noqa: E402
import vpp_ledger as VL                        # noqa: E402
import _tmpdirs                                # noqa: E402


class _Frozen:
    """Freeze datetime.now() for the plugin's methods (they take no `now`)."""

    def __init__(self, now):
        self.now = now

    def __enter__(self):
        now = self.now

        class _Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now if tz is None else now.astimezone(tz)
        self.real = plugin.datetime
        plugin.datetime = _Clock
        return self

    def __exit__(self, *exc):
        plugin.datetime = self.real
        return False


def _logged(mock):
    """Every line a patched plugin.log or plugin.vpp_log was given, as one string."""
    return " | ".join(str(c.args[0]) for c in mock.call_args_list if c.args)


# ============================================================
# 38 and 39: the storm sources
# ============================================================

_ATOM = "http://www.w3.org/2005/Atom"
_CAP  = "urn:oasis:names:tc:emergency:cap:1.2"
_NS   = {"atom": _ATOM, "cap": _CAP}
_LAT, _LON = 52.5, -1.5
_COVERS    = "52,-2 53,-2 53,-1 52,-1 52,-2"
_ELSEWHERE = "50,-1 51,-1 51,0 50,0 50,-1"


def _cap_entry(*polygons):
    import xml.etree.ElementTree as ET
    body = "".join(f"<cap:polygon>{p}</cap:polygon>" for p in polygons)
    return ET.fromstring(
        f'<entry xmlns="{_ATOM}" xmlns:cap="{_CAP}"><title>Amber wind warning</title>{body}</entry>')


_MO_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Met Office warnings for UK</title>
<item><title>Amber warning of wind affecting North East England</title>
<description>Amber warning of wind affecting North East England: Durham valid from 2000 Sat 24 Oct to 2100 Sun 25 Oct</description></item>
<item><title>Yellow warning of wind affecting Wales</title>
<description>Yellow warning of wind affecting Wales: Powys valid from 1100 Sat 24 Oct to 2100 Sun 25 Oct</description></item>
</channel></rss>"""

_MO_RSS_ELSEWHERE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Met Office warnings for UK</title>
<item><title>Yellow warning of wind affecting Wales</title>
<description>Yellow warning of wind affecting Wales: Powys valid from 1100 Sat 24 Oct to 2100 Sun 25 Oct</description></item>
</channel></rss>"""

_MO_RSS_NEW_WORDING = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Met Office warnings for UK</title>
<item><title>Wind warning (amber) for North East England</title>
<description>valid from 2000 Sat 24 Oct to 2100 Sun 25 Oct</description></item>
</channel></rss>"""

_MO_RSS_QUIET = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Met Office warnings for UK</title></channel></rss>"""

_MO_NOW = datetime(2026, 10, 24, 7, 50, tzinfo=timezone.utc)


class TestFinding38MetOfficeRegionThatMatchesNothing(unittest.TestCase):
    """A region name that matches no item is not, by itself, an all-clear."""

    def test_a_mistyped_region_is_unknown_and_the_reason_names_what_the_feed_carries(self):
        level, reason = storm_watch.check_met_office_level(
            "North-East England", _MO_NOW, xml_bytes=_MO_RSS)
        self.assertIsNone(level)
        self.assertIn("North East England and Wales", str(reason))
        self.assertIn("North-East England", str(reason))

    def test_the_house_region_with_warnings_only_elsewhere_is_a_real_all_clear(self):
        level, _ = storm_watch.check_met_office_level(
            "North East England", _MO_NOW, xml_bytes=_MO_RSS_ELSEWHERE)
        self.assertEqual(level, "none")

    def test_the_known_region_is_matched_whatever_its_case(self):
        level, _ = storm_watch.check_met_office_level(
            "north east england", _MO_NOW, xml_bytes=_MO_RSS_ELSEWHERE)
        self.assertEqual(level, "none")

    def test_titles_in_a_wording_the_parser_cannot_read_are_unknown(self):
        level, reason = storm_watch.check_met_office_level(
            "North East England", _MO_NOW, xml_bytes=_MO_RSS_NEW_WORDING)
        self.assertIsNone(level)
        self.assertIn("could be read", str(reason))

    def test_a_feed_with_no_warnings_at_all_is_still_all_clear(self):
        level, _ = storm_watch.check_met_office_level(
            "North East England", _MO_NOW, xml_bytes=_MO_RSS_QUIET)
        self.assertEqual(level, "none")

    def test_a_mistyped_region_that_reads_unknown_leaves_meteoalarm_to_decide(self):
        mo = storm_watch.check_met_office_level("Durham", _MO_NOW, xml_bytes=_MO_RSS)
        level, _ = plugin._combine_storm_sources((None, "MeteoAlarm unavailable"), mo)
        self.assertIsNone(level, "both unknown: the held level must stay held")


class TestFinding39PolygonThatCannotBeRead(unittest.TestCase):
    """A polygon element with no usable area is 'no area data', so it is kept."""

    def test_an_empty_polygon_element_is_kept(self):
        self.assertTrue(storm_watch._warning_covers_location(_cap_entry(""), _NS, _LAT, _LON))

    def test_a_polygon_with_another_separator_is_kept(self):
        entry = _cap_entry("52;-2 53;-2 53;-1 52;-1")
        self.assertTrue(storm_watch._warning_covers_location(entry, _NS, _LAT, _LON))

    def test_a_polygon_of_two_points_is_kept(self):
        self.assertTrue(storm_watch._warning_covers_location(_cap_entry("52,-2 53,-2"), _NS, _LAT, _LON))

    def test_a_readable_polygon_elsewhere_still_excludes_the_warning(self):
        self.assertFalse(storm_watch._warning_covers_location(_cap_entry(_ELSEWHERE), _NS, _LAT, _LON))

    def test_one_readable_polygon_elsewhere_beside_a_broken_one_still_excludes(self):
        entry = _cap_entry("", _ELSEWHERE)
        self.assertFalse(storm_watch._warning_covers_location(entry, _NS, _LAT, _LON))

    def test_a_readable_polygon_over_the_site_includes_it(self):
        self.assertTrue(storm_watch._warning_covers_location(_cap_entry(_COVERS), _NS, _LAT, _LON))


# ============================================================
# 48 and 49: the Axle window state machine
# ============================================================

def _event(start, end):
    return {"start_time": start, "end_time": end, "import_export": "export",
            "duration_hrs": (end - start).total_seconds() / 3600.0}


def _vpp_plugin(tmp, state, stored):
    p = DE._mk(tmp)
    for name in ("_restore_discharge_cutoff", "_update_vpp_device", "_flux_preempt",
                 "_trigger_event", "_drive_vpp_export", "_set_vpp_discharge_cutoff",
                 "_write_vpp_event_header", "_log_vpp_snapshot", "_start_vpp_precharge",
                 "_record_vpp_api_status"):
        setattr(p, name, MagicMock())
    p._flux_sale_can_carry = MagicMock(return_value=False)
    p._event_is_daytime    = MagicMock(return_value=False)
    p.debug = False
    p.store.update({"vpp_state": state, "vpp_event": stored,
                    "vpp_active": state == plugin.VPP_ACTIVE,
                    "export_active": state == plugin.VPP_ACTIVE,
                    "grid_export_daily_kwh": 12.0, "vpp_export_start_kwh": 8.0})
    p.pluginPrefs["axleEnabled"] = True
    p.axle = MagicMock()
    return p


class TestFinding48TheNextWindowIsPickedUpOnTheSamePoll(unittest.TestCase):
    """The poll that closes one window is handed the next one; it must not wait."""

    FIRST = _event(datetime(2026, 11, 3, 17, 0, tzinfo=timezone.utc),
                   datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc))

    def _closing(self, nxt, now):
        p = _vpp_plugin(_tmpdirs.mkdtemp(), plugin.VPP_ACTIVE, self.FIRST)

        def _end(_now, _stored):
            p.store.update({"vpp_state": plugin.VPP_IDLE, "vpp_event": None,
                            "vpp_active": False, "export_active": False})
        p._end_vpp_export = MagicMock(side_effect=_end)
        with _Frozen(now), patch.object(plugin, "vpp_log"):
            p._apply_vpp_event(nxt)
        return p

    def test_a_window_already_under_way_goes_straight_to_active(self):
        nxt = _event(datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc),
                     datetime(2026, 11, 3, 19, 0, tzinfo=timezone.utc))
        p = self._closing(nxt, datetime(2026, 11, 3, 18, 2, 30, tzinfo=timezone.utc))
        p._end_vpp_export.assert_called_once()
        self.assertEqual(p.store["vpp_state"], plugin.VPP_ACTIVE,
                         "the window that follows straight on waited for a later poll")
        self.assertIs(p.store["vpp_event"], nxt)
        self.assertTrue(p.store["vpp_active"])

    def test_a_window_a_few_minutes_off_is_announced_so_the_poll_runs_every_minute(self):
        nxt = _event(datetime(2026, 11, 3, 18, 10, tzinfo=timezone.utc),
                     datetime(2026, 11, 3, 19, 10, tzinfo=timezone.utc))
        p = self._closing(nxt, datetime(2026, 11, 3, 18, 2, 30, tzinfo=timezone.utc))
        self.assertEqual(p.store["vpp_state"], plugin.VPP_ANNOUNCED)
        self.assertIs(p.store["vpp_event"], nxt)
        self.assertEqual(p._vpp_poll_interval(), 60)

    def test_the_window_just_closed_is_not_started_again(self):
        """Axle can go on returning the event that has just ended."""
        same = dict(self.FIRST)
        p = self._closing(same, datetime(2026, 11, 3, 18, 2, 30, tzinfo=timezone.utc))
        p._end_vpp_export.assert_called_once()
        self.assertEqual(p.store["vpp_state"], plugin.VPP_IDLE)
        self.assertIsNone(p.store["vpp_event"])

    def test_a_window_still_running_is_left_alone(self):
        nxt = _event(datetime(2026, 11, 3, 18, 10, tzinfo=timezone.utc),
                     datetime(2026, 11, 3, 19, 10, tzinfo=timezone.utc))
        p = self._closing(nxt, datetime(2026, 11, 3, 17, 30, tzinfo=timezone.utc))
        p._end_vpp_export.assert_not_called()
        self.assertEqual(p.store["vpp_state"], plugin.VPP_ACTIVE)
        self.assertIs(p.store["vpp_event"], self.FIRST)


class TestFinding49AWindowNobodyWillStartIsStoodDown(unittest.TestCase):
    """Unticking Axle, or losing its token, must not leave a window stored."""

    def _waiting(self, state, cutoff_raised=False):
        now = datetime.now(timezone.utc)
        ev  = _event(now + timedelta(minutes=20), now + timedelta(minutes=80))
        p   = _vpp_plugin(_tmpdirs.mkdtemp(), state, ev)
        p.store["vpp_cutoff_raised"]  = cutoff_raised
        p.store["vpp_charge_stopped"] = True
        return p

    def test_unticking_axle_drops_an_announced_window_and_says_so(self):
        p = self._waiting(plugin.VPP_ANNOUNCED)
        p.pluginPrefs["axleEnabled"] = False
        with patch.object(plugin, "vpp_log") as said:
            p._poll_vpp()
        self.assertEqual(p.store["vpp_state"], plugin.VPP_IDLE)
        self.assertIsNone(p.store["vpp_event"])
        self.assertFalse(p.store["vpp_active"])
        self.assertFalse(p.store["vpp_charge_stopped"])
        p._restore_discharge_cutoff.assert_not_called()      # it was never raised
        p.axle.get_next_event.assert_not_called()
        self.assertIn("switched off in Configure", _logged(said))

    def test_losing_the_token_drops_a_pre_charging_window_and_puts_the_floor_back(self):
        p = self._waiting(plugin.VPP_PRE_CHARGING, cutoff_raised=True)
        p.axle = None
        with patch.object(plugin, "vpp_log") as said:
            p._poll_vpp()
        self.assertEqual(p.store["vpp_state"], plugin.VPP_IDLE)
        self.assertIsNone(p.store["vpp_event"])
        p._restore_discharge_cutoff.assert_called_once()
        self.assertIn("no Axle API token", _logged(said))

    def test_it_is_said_once_not_on_every_poll(self):
        p = self._waiting(plugin.VPP_ANNOUNCED)
        p.pluginPrefs["axleEnabled"] = False
        with patch.object(plugin, "vpp_log") as said:
            p._poll_vpp()
            p._poll_vpp()
            p._poll_vpp()
        self.assertEqual(_logged(said).count("is dropped"), 1)

    def test_a_window_already_running_is_left_to_its_own_end(self):
        p = self._waiting(plugin.VPP_ACTIVE)
        p.pluginPrefs["axleEnabled"] = False
        stored = p.store["vpp_event"]
        with patch.object(plugin, "vpp_log"):
            p._poll_vpp()
        self.assertEqual(p.store["vpp_state"], plugin.VPP_ACTIVE)
        self.assertIs(p.store["vpp_event"], stored)


# ============================================================
# 50, 51 and 56: the Axle account read
# ============================================================

_AA_NOW = datetime(2026, 9, 12, 17, 0, tzinfo=timezone.utc)


def _jwt(exp, site_id="site-abc"):
    """A JWT-shaped string with the two claims the reader uses. `exp` goes in as given."""
    claims = {"sub": "axle-vpp", "internal_site_id": site_id, "exp": exp}
    raw = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{raw}.signature"


def _token_mail(token, sender="Axle Energy <noreply@axle.energy>", extra_headers=b""):
    body = (b"From: " + sender.encode() + b"\n" + extra_headers
            + b"Subject: Your Axle account\n"
            b"Date: Fri, 11 Sep 2026 10:00:00 +0000\n"
            b"Content-Type: text/plain; charset=utf-8\n\n"
            b"Open https://app.axle.energy/app/account?token=" + token.encode() + b" to sign in.\n")
    return b"%d\n" % len(body) + body


def _mail_store(td, **files):
    d = os.path.join(td, "V10", "INBOX.mbox", "Data", "0", "Messages")
    os.makedirs(d, exist_ok=True)
    for name, raw in files.items():
        with open(os.path.join(d, name + ".emlx"), "wb") as fh:
            fh.write(raw)
    return os.path.join(td, "V*")


class TestFinding50WhichTokenMayBeUsed(unittest.TestCase):

    def _walk(self, *pairs):
        return [(_jwt(int(e.timestamp()), s), e, s) for e, s in pairs]

    def test_a_token_for_another_site_does_not_displace_the_held_one(self):
        walk = self._walk((_AA_NOW + timedelta(days=2), "site-abc"),
                          (_AA_NOW + timedelta(days=6), "someone-else"))
        got = AA.newest_live_token(now=_AA_NOW.timestamp(), iterator=walk, site_id="site-abc")
        self.assertEqual(got[2], "site-abc")

    def test_only_another_sites_token_means_no_token_for_the_held_site(self):
        walk = self._walk((_AA_NOW + timedelta(days=6), "someone-else"))
        self.assertIsNone(
            AA.newest_live_token(now=_AA_NOW.timestamp(), iterator=walk, site_id="site-abc"))

    def test_a_token_dated_years_ahead_never_wins(self):
        """Its claims are read unsigned, and the latest expiry is the one chosen."""
        walk = self._walk((_AA_NOW + timedelta(days=3), "site-abc"),
                          (_AA_NOW + timedelta(days=3650), "site-abc"))
        got = AA.newest_live_token(now=_AA_NOW.timestamp(), iterator=walk)
        self.assertIsNotNone(got)
        self.assertEqual(got[1], _AA_NOW + timedelta(days=3))

    def test_a_real_seven_day_token_is_still_chosen(self):
        walk = self._walk((_AA_NOW + timedelta(days=7), "site-abc"))
        self.assertIsNotNone(AA.newest_live_token(now=_AA_NOW.timestamp(), iterator=walk))

    def test_a_token_in_a_mail_that_is_not_from_axle_is_not_read(self):
        """The byte test passes any message that mentions axle.energy."""
        good = _jwt(int((_AA_NOW + timedelta(days=5)).timestamp()))
        with tempfile.TemporaryDirectory() as td:
            g = _mail_store(td, forwarded=_token_mail(good, sender="A Friend <friend@example.com>"))
            self.assertEqual(list(AA.iter_mail_tokens(root_glob=g, now=_AA_NOW.timestamp())), [])
            g = _mail_store(td, real=_token_mail(good))
            self.assertEqual(len(list(AA.iter_mail_tokens(root_glob=g, now=_AA_NOW.timestamp()))), 1)

    def test_a_site_id_that_is_not_a_plain_id_is_skipped(self):
        for bad in ("../../admin", "a b", "site?x=1", "", "x" * 65):
            with self.subTest(site=bad), tempfile.TemporaryDirectory() as td:
                tok = _jwt(int((_AA_NOW + timedelta(days=5)).timestamp()), site_id=bad)
                g = _mail_store(td, m=_token_mail(tok))
                self.assertEqual(
                    list(AA.iter_mail_tokens(root_glob=g, now=_AA_NOW.timestamp())), [])

    def test_no_request_is_made_for_a_site_id_that_is_not_a_plain_id(self):
        getter = MagicMock(return_value=(200, "[]"))
        for bad in ("../../admin", "a/b", "x&token=y", None, 17):
            with self.subTest(site=bad):
                events = AA.fetch_events(bad, "tok", getter=getter)
                self.assertIsNone(events["events"])
                self.assertIn("not a plain id", events["note"])
                account = AA.fetch_account(bad, "tok", getter=getter)
                self.assertIsNone(account["payload"])
                self.assertIn("not a plain id", account["note"])
        getter.assert_not_called()

    def test_a_long_run_of_headers_does_not_hide_the_mail(self):
        """Received, ARC and DKIM lines can push From past the first 4 KB."""
        good = _jwt(int((_AA_NOW + timedelta(days=5)).timestamp()))
        pad  = b"".join(b"X-Relay-%03d: %s\n" % (i, b"h" * 70) for i in range(70))
        self.assertGreater(len(pad), 5000)
        raw = _token_mail(good).replace(b"From: ", pad + b"From: ", 1)
        with tempfile.TemporaryDirectory() as td:
            g = _mail_store(td, m=raw)
            self.assertEqual(len(list(AA.iter_mail_tokens(root_glob=g, now=_AA_NOW.timestamp()))), 1)


class TestFinding50ThePluginKeepsToTheSiteItHasRead(unittest.TestCase):

    def _p(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.pluginPrefs.update({"axleReadAccount": True, "axleEnabled": True})
        p._merge_axle_payload    = MagicMock(return_value=0)
        p._check_unsettled_money = MagicMock()
        return p

    def _run(self, p, walk):
        events  = MagicMock(return_value={"events": [], "note": ""})
        account = MagicMock(return_value={"payload": None, "note": "not tried"})
        now     = datetime.now(timezone.utc)
        tokens  = [(_jwt(int((now + timedelta(days=d)).timestamp()), s),
                    now + timedelta(days=d), s) for d, s in walk]
        with patch.object(plugin._axle_account, "iter_mail_tokens", return_value=tokens), \
             patch.object(plugin._axle_account, "fetch_events", events), \
             patch.object(plugin._axle_account, "fetch_account", account), \
             patch.object(plugin, "vpp_log") as said:
            p._poll_axle_account()
        return events, _logged(said)

    def test_the_first_site_read_is_remembered(self):
        p = self._p()
        events, _ = self._run(p, [(3, "site-abc")])
        self.assertEqual(events.call_args[0][0], "site-abc")
        self.assertEqual(p.store.get("axle_site_id"), "site-abc")

    def test_another_sites_link_is_not_followed_and_the_log_says_why(self):
        p = self._p()
        p.store["axle_site_id"] = "site-abc"
        events, said = self._run(p, [(6, "someone-else")])
        events.assert_not_called()
        p._merge_axle_payload.assert_not_called()
        self.assertIn("different site", said)
        self.assertEqual(p.store["axle_site_id"], "site-abc")

    def test_the_held_sites_link_is_used_though_another_expires_later(self):
        p = self._p()
        p.store["axle_site_id"] = "site-abc"
        events, _ = self._run(p, [(6, "someone-else"), (2, "site-abc")])
        self.assertEqual(events.call_args[0][0], "site-abc")

    def test_the_site_survives_a_restart(self):
        p = self._p()
        p.store["axle_site_id"] = "site-abc"
        path = os.path.join(p.data_dir, "accumulators.json")
        plugin.Plugin._save_accumulators_locked(p, path)
        q = DE._mk(p.data_dir)
        q._load_accumulators()
        self.assertEqual(q.store.get("axle_site_id"), "site-abc")


class TestFinding51AnExpiryThatCannotBeADate(unittest.TestCase):
    """One bad token must not end the walk before a good one is reached."""

    def _tokens(self, bad_exp_json):
        good = _jwt(int((_AA_NOW + timedelta(days=5)).timestamp()))
        claims = '{"sub": "axle-vpp", "internal_site_id": "site-abc", "exp": %s}' % bad_exp_json
        raw = base64.urlsafe_b64encode(claims.encode()).decode().rstrip("=")
        bad = f"header.{raw}.signature"
        with tempfile.TemporaryDirectory() as td:
            # "a" sorts first, so the bad one is met before the good one.
            g = _mail_store(td, a_bad=_token_mail(bad), b_good=_token_mail(good))
            return list(AA.iter_mail_tokens(root_glob=g, now=_AA_NOW.timestamp())), good

    def test_each_impossible_expiry_is_skipped_and_the_good_token_is_still_found(self):
        for bad in ("NaN", "Infinity", "-Infinity", "1e20", "253402300800000", "true", '"soon"'):
            with self.subTest(exp=bad):
                found, good = self._tokens(bad)
                self.assertEqual([t[0] for t in found], [good])

    def test_the_whole_lookup_answers_with_the_good_token(self):
        good = _jwt(int((_AA_NOW + timedelta(days=5)).timestamp()))
        claims = '{"internal_site_id": "site-abc", "exp": 1e20}'
        bad = "header.%s.signature" % base64.urlsafe_b64encode(claims.encode()).decode().rstrip("=")
        with tempfile.TemporaryDirectory() as td:
            g = _mail_store(td, a_bad=_token_mail(bad), b_good=_token_mail(good))
            got = AA.newest_live_token(root_glob=g, now=_AA_NOW.timestamp())
        self.assertIsNotNone(got)
        self.assertEqual(got[0], good)


class TestFinding56TheDecoderIsBounded(unittest.TestCase):

    def test_a_chain_nested_past_the_recursion_limit_is_a_value_error(self):
        depth = 5000
        table = [[i + 1] for i in range(depth)] + ["end"]
        with self.assertRaises(ValueError):
            AA.decode_single_fetch(json.dumps(table))

    def test_a_table_that_doubles_at_every_step_is_refused_quickly(self):
        """Each entry points twice at the next: 2 to the 60 values if walked."""
        table = [[i + 1, i + 1] for i in range(60)] + ["end"]
        began = time.monotonic()
        with self.assertRaises(ValueError):
            AA.decode_single_fetch(json.dumps(table))
        self.assertLess(time.monotonic() - began, 10.0)

    def test_fetch_account_turns_either_into_a_note(self):
        deep   = json.dumps([[i + 1] for i in range(5000)] + ["end"])
        doubled = json.dumps([[i + 1, i + 1] for i in range(60)] + ["end"])
        for name, text in (("deep", deep), ("doubled", doubled)):
            with self.subTest(payload=name):
                got = AA.fetch_account("site-abc", "tok", getter=lambda u, t, to: (200, text))
                self.assertIsNone(got["payload"])
                self.assertIn("could not be decoded", got["note"])

    def test_an_ordinary_payload_still_decodes(self):
        table = [{"_1": 2}, "transactions", [3], {"_4": 5}, "credit_pence", 384]
        self.assertEqual(AA.decode_single_fetch(json.dumps(table)),
                         {"transactions": [{"credit_pence": 384}]})


# ============================================================
# 52: an event Axle say this house opted out of
# ============================================================

class TestFinding52AnOptedOutEvent(unittest.TestCase):

    REPLY = {"start_time": "2026-03-20T18:00:00+00:00",
             "end_time":   "2026-03-20T19:30:00+00:00",
             "import_export": "export", "updated_at": "2026-03-20T10:00:00+00:00"}

    def _api(self, **extra):
        api = axle_api.AxleAPI("token123", logger=MagicMock())
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b'{"x":1}'
        resp.text = '{"x":1}'
        resp.json.return_value = dict(self.REPLY, **extra)
        return api, resp

    def _ask(self, api, resp, times=1):
        got = None
        with patch.object(axle_api.requests, "get", MagicMock(return_value=resp)):
            for _ in range(times):
                got = api.get_next_event()
        return got

    def test_an_event_marked_opted_out_is_not_handed_to_the_state_machine(self):
        api, resp = self._api(opted_out=True)
        self.assertIsNone(self._ask(api, resp))
        self.assertIsNone(api.last_error, "an opted-out event is an answer, not a failed poll")

    def test_it_is_said_once_for_the_event_not_on_every_poll(self):
        api, resp = self._api(opted_out=True)
        self._ask(api, resp, times=4)
        said = [str(c.args[0]) for c in api.logger.warning.call_args_list]
        self.assertEqual(len([s for s in said if "opted out" in s]), 1, said)

    def test_the_usual_false_is_driven_as_before(self):
        api, resp = self._api(opted_out=False)
        self.assertIsNotNone(self._ask(api, resp))
        api.logger.warning.assert_not_called()

    def test_a_reply_without_the_field_is_driven_as_before(self):
        api, resp = self._api()
        self.assertIsNotNone(self._ask(api, resp))

    def test_a_value_never_seen_before_is_said_once_and_the_event_still_driven(self):
        """Only a plain true stands the event down: guessing could switch every event off."""
        api, resp = self._api(opted_out="2026-03-20T09:00:00+00:00")
        self.assertIsNotNone(self._ask(api, resp, times=3))
        said = [str(c.args[0]) for c in api.logger.warning.call_args_list]
        self.assertEqual(len([s for s in said if "not been seen before" in s]), 1, said)

    def _ledger(self, opted_out_at):
        led, _ = VL.import_axle_payload(VL.empty_ledger(), {"events": [
            {"start_time": "2026-08-01T19:00:00+00:00", "end_time": "2026-08-01T20:00:00+00:00",
             "opted_out_at": opted_out_at, "settled_via": None}]},
            fetched_at="2026-08-18T18:00:00+00:00")
        return VL.summarise(led, now=datetime(2026, 8, 18, 19, 0, tzinfo=timezone.utc))

    def test_an_opted_out_event_is_not_waiting_for_money(self):
        view = self._ledger("2026-08-01T12:00:00+00:00")
        self.assertEqual(view["events_pending"], 0)
        self.assertEqual(view["events_settled"], 0, "opted out is not settled either")
        self.assertEqual(view["events_opted_out"], 1)
        self.assertEqual(VL.ledger_problem(view, 7), "")

    def test_an_event_not_opted_out_still_raises_the_alarm_after_a_week(self):
        view = self._ledger(None)
        self.assertEqual(view["events_pending"], 1)
        self.assertNotEqual(VL.ledger_problem(view, 7), "")


# ============================================================
# 53 and 113: the settlement mail
# ============================================================

_MAIL_SENDER  = "Axle Energy <noreply@axle.energy>"
_MAIL_SUBJECT = "Recent grid event - results are in!"
_MAIL_AT      = datetime(2026, 8, 19, 16, 32, tzinfo=timezone.utc)
_TWO_WINDOWS  = [("2026-08-16T16:00:00+00:00", "2026-08-16T17:00:00+00:00", 1.31),
                 ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00", 3.997)]


def _mail_body(kwh):
    return (f"Hey, We've crunched the numbers - you exported {kwh:.2f} kWh during the grid "
            f"event on Sun 16th August. You earned GBP {kwh:.2f}. {kwh:.2f} kWh @ GBP 1.00/kWh")


class TestFinding53TwoWindowsOnOneDate(unittest.TestCase):

    def _parse(self, kwh, windows):
        return AE.parse_settlement_email(_MAIL_SENDER, _MAIL_SUBJECT, _mail_body(kwh), _MAIL_AT,
                                         window_lookup=lambda d: windows)

    def test_each_mail_is_keyed_to_the_window_its_kwh_belongs_to(self):
        evening = self._parse(3.87, _TWO_WINDOWS)
        self.assertEqual(evening["note"], "")
        self.assertEqual(evening["payload"]["transactions"][0]["start_time"],
                         "2026-08-16T19:00:00+00:00")
        afternoon = self._parse(1.25, _TWO_WINDOWS)
        self.assertEqual(afternoon["note"], "")
        self.assertEqual(afternoon["payload"]["transactions"][0]["start_time"],
                         "2026-08-16T16:00:00+00:00")
        self.assertNotEqual(evening["payload"]["transactions"][0]["transaction_id"],
                            afternoon["payload"]["transactions"][0]["transaction_id"])

    def test_two_windows_the_figure_cannot_tell_apart_are_refused_by_name(self):
        close = [("2026-08-16T16:00:00+00:00", "2026-08-16T17:00:00+00:00", 3.7),
                 ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00", 3.997)]
        got = self._parse(3.87, close)
        self.assertIsNone(got["payload"])
        self.assertIn("2 events", got["note"])
        self.assertIn("2026-08-16T16:00 and 2026-08-16T19:00", got["note"])

    def test_a_window_with_no_figure_of_our_own_is_never_the_one_chosen(self):
        """Edited in batch H (audit of batch E). This used to assert that a date
        with one window of ours and one with no figure was refused whatever the
        mail said, which left the mail for the window this plugin drove unfiled.
        The window with no figure is still never chosen, by elimination or
        otherwise: a mail whose figure fits ours is keyed to ours, and one whose
        figure fits nothing we hold is refused. The rest is pinned in
        test_review_2026_12_06_followup.py, point 4."""
        blind = [("2026-08-16T16:00:00+00:00", "2026-08-16T17:00:00+00:00", None),
                 ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00", 3.997)]
        for kwh in (1.25, 2.6, 4.6, 9.0):
            self.assertIsNone(self._parse(kwh, blind)["payload"], kwh)
        fits = self._parse(3.87, blind)
        self.assertEqual(fits["payload"]["transactions"][0]["start_time"],
                         "2026-08-16T19:00:00+00:00")

    def test_one_window_is_keyed_as_it_always_was(self):
        got = self._parse(3.87, ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00"))
        self.assertEqual(got["note"], "")
        self.assertEqual(got["window"], ("2026-08-16T19:00:00+00:00", "2026-08-16T20:00:00+00:00"))

    def _plugin(self, td):
        path = os.path.join(td, "vpp_ledger.json")
        rows = [{"start_time": s, "end_time": e, "export_kwh": k + 0.3, "window_kwh": k,
                 "rate_per_kwh": 1.0, "estimate_gbp": k, "driver": "self"}
                for s, e, k in _TWO_WINDOWS]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "axle": {}, "local": rows}, fh)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger      = MagicMock()
        p.pluginPrefs = {"axleEnabled": True, "ledgerStaleDays": "7"}
        p.store       = {"vpp_ledger_stale": "", "vpp_ledger_logged": 0.0}
        p._vpp_ledger_path   = MagicMock(return_value=path)
        p._vpp_ledger_cache  = None
        p._update_vpp_device = MagicMock()
        return p, path

    def test_the_plugin_offers_both_windows_with_its_own_figures(self):
        with tempfile.TemporaryDirectory() as td:
            p, _ = self._plugin(td)
            self.assertEqual(p._window_for_event_date(date(2026, 8, 16)), _TWO_WINDOWS)

    def test_both_mails_of_a_two_event_day_are_filed_and_neither_overwrites_the_other(self):
        with tempfile.TemporaryDirectory() as td:
            p, path = self._plugin(td)
            with patch.object(plugin, "vpp_log"):
                for _ in range(2):                    # the scan re-reads every mail
                    p._ingest_settlement_email(_MAIL_SENDER, _MAIL_SUBJECT, _mail_body(3.87), _MAIL_AT)
                    p._ingest_settlement_email(_MAIL_SENDER, _MAIL_SUBJECT, _mail_body(1.25), _MAIL_AT)
            with open(path, encoding="utf-8") as fh:
                rows = json.load(fh)["axle"]["transactions"]
            got = sorted((r["start_time"], r["credit_pence"]) for r in rows)
            self.assertEqual(got, [("2026-08-16T16:00:00+00:00", 125),
                                   ("2026-08-16T19:00:00+00:00", 387)])


class TestFinding113TheMailPrefilter(unittest.TestCase):

    BODY = (b"Content-Type: text/plain; charset=utf-8\n\n"
            b"you exported 3.87 kWh during the grid event on Sun 16th August. "
            b"You earned GBP 3.87. 3.87 kWh @ GBP 1.00/kWh\n")

    def _found(self, headers):
        raw = headers + b"Date: Wed, 19 Aug 2026 16:32:00 +0000\n" + self.BODY
        with tempfile.TemporaryDirectory() as td:
            g = _mail_store(td, m=b"%d\n" % len(raw) + raw)
            return list(AE.iter_settlement_messages(root_glob=g))

    def test_a_subject_sent_encoded_is_still_found(self):
        coded = base64.b64encode(b"Recent grid event - results are in!")
        got = self._found(b"From: Axle Energy <noreply@axle.energy>\n"
                          b"Subject: =?UTF-8?B?" + coded + b"?=\n")
        self.assertEqual(len(got), 1)
        self.assertIn("results are in", got[0][1])

    def test_a_subject_in_another_case_is_still_found(self):
        got = self._found(b"From: Axle Energy <noreply@axle.energy>\n"
                          b"Subject: Recent Grid Event - Results Are In!\n")
        self.assertEqual(len(got), 1)

    def test_a_sender_address_in_another_case_is_still_found(self):
        got = self._found(b"From: Axle Energy <NoReply@Axle.Energy>\n"
                          b"Subject: Recent grid event - results are in!\n")
        self.assertEqual(len(got), 1)

    def test_headers_longer_than_four_kilobytes_do_not_hide_it(self):
        pad = b"".join(b"X-Relay-%03d: %s\n" % (i, b"h" * 70) for i in range(70))
        got = self._found(pad + b"From: Axle Energy <noreply@axle.energy>\n"
                          b"Subject: Recent grid event - results are in!\n")
        self.assertEqual(len(got), 1)

    def test_other_axle_mail_and_other_senders_are_still_left_out(self):
        self.assertEqual(self._found(b"From: Axle Energy <noreply@axle.energy>\n"
                                     b"Subject: Upcoming Grid Event\n"), [])
        self.assertEqual(self._found(b"From: A Friend <friend@example.com>\n"
                                     b"Subject: Fwd: results are in (noreply@axle.energy)\n"), [])


# ============================================================
# 55, 110, 111 and 112: the ledger view
# ============================================================

class TestFinding55TheLedgerViewAgesWithTheClock(unittest.TestCase):

    def test_the_wait_for_a_settlement_grows_though_nothing_writes_the_file(self):
        td   = _tmpdirs.mkdtemp()
        path = os.path.join(td, "vpp_ledger.json")
        started = datetime.now(timezone.utc) - timedelta(days=5)
        led = VL.empty_ledger()
        led["local"] = [{"start_time": started.isoformat(),
                         "end_time": (started + timedelta(hours=1)).isoformat(),
                         "export_kwh": 4.0, "window_kwh": 3.9, "rate_per_kwh": 1.0,
                         "estimate_gbp": 3.9, "driver": "self"}]
        led["axle"]["fetched_at"] = (started + timedelta(days=4)).isoformat()   # an import a day ago
        VL.save_ledger(path, led)
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p._vpp_ledger_path  = MagicMock(return_value=path)
        p._vpp_ledger_cache = None

        first = p._vpp_ledger_summary()
        self.assertLess(first["oldest_pending_days"], 7)
        self.assertEqual(VL.ledger_problem(first, 7), "")

        real_now = datetime.now(timezone.utc)

        class _Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return real_now + timedelta(days=3)
        with patch.object(plugin.time, "time", return_value=time.time() + 3 * 86400), \
             patch.object(VL, "datetime", _Later):
            later = p._vpp_ledger_summary()
        self.assertGreater(later["oldest_pending_days"], 7,
                           "three days on, the unpaid event was still shown as five days old")
        self.assertNotEqual(VL.ledger_problem(later, 7), "")

    def test_within_the_hour_the_view_is_still_served_from_the_cache(self):
        td   = _tmpdirs.mkdtemp()
        path = os.path.join(td, "vpp_ledger.json")
        VL.save_ledger(path, VL.empty_ledger())
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p._vpp_ledger_path  = MagicMock(return_value=path)
        p._vpp_ledger_cache = None
        with patch.object(plugin.time, "time", return_value=3600.0 * 500000 + 10):
            first = p._vpp_ledger_summary()
        with patch.object(plugin.time, "time", return_value=3600.0 * 500000 + 3500):
            self.assertIs(p._vpp_ledger_summary(), first)


class TestFinding110AWindowAcrossTheClockChange(unittest.TestCase):
    """Elapsed hours, not wall-clock hours, on the two nights the clocks move."""

    def _hours(self, start_utc, end_utc, day):
        lon = plugin._to_london
        return plugin.Plugin._vpp_overlap_hours(lon(start_utc), lon(end_utc), day)

    def test_the_autumn_night_the_clocks_go_back(self):
        # 00:30 BST to 01:30 GMT on 25-Oct-2026 is two hours of real time.
        start = datetime(2026, 10, 24, 23, 30, tzinfo=timezone.utc)
        end   = datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc)
        self.assertAlmostEqual(self._hours(start, end, date(2026, 10, 25)), 2.0)

    def test_the_spring_night_the_clocks_go_forward(self):
        # 00:30 GMT to 02:30 BST on 29-Mar-2026 is one hour of real time.
        start = datetime(2026, 3, 29, 0, 30, tzinfo=timezone.utc)
        end   = datetime(2026, 3, 29, 1, 30, tzinfo=timezone.utc)
        self.assertAlmostEqual(self._hours(start, end, date(2026, 3, 29)), 1.0)

    def test_an_ordinary_summer_evening_and_winter_evening_are_unchanged(self):
        for start in (datetime(2026, 7, 14, 17, 0, tzinfo=timezone.utc),
                      datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)):
            with self.subTest(day=start.date()):
                end = start + timedelta(hours=1, minutes=30)
                self.assertAlmostEqual(self._hours(start, end, start.date()), 1.5)

    def test_a_window_over_midnight_still_splits_between_the_two_days(self):
        start = datetime(2026, 7, 14, 22, 0, tzinfo=timezone.utc)      # 11pm BST
        end   = datetime(2026, 7, 15, 0, 0, tzinfo=timezone.utc)       # 1am BST
        self.assertAlmostEqual(self._hours(start, end, date(2026, 7, 14)), 1.0)
        self.assertAlmostEqual(self._hours(start, end, date(2026, 7, 15)), 1.0)


class TestFinding111TheMonthToDate(unittest.TestCase):

    def _view(self, txs, now):
        led, _ = VL.import_axle_payload(VL.empty_ledger(), {"transactions": txs},
                                        fetched_at=now.isoformat())
        return VL.summarise(led, now=now)

    def test_an_event_just_after_midnight_on_the_first_counts_in_the_new_month_in_summer(self):
        # 00:30 BST on 1 September is 23:30 UTC on 31 August.
        txs = [{"transaction_type": "flex event", "transaction_id": "t-1",
                "start_time": "2026-08-31T23:30:00+00:00", "end_time": "2026-09-01T00:30:00+00:00",
                "flex_kwh": -3.9, "credit_pence": 390}]
        view = self._view(txs, datetime(2026, 9, 2, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(view["month_to_date_gbp"], 3.90)
        august = self._view(txs, datetime(2026, 8, 31, 23, 45, tzinfo=timezone.utc))
        self.assertEqual(august["month_to_date_gbp"], 3.90,
                         "at 00:45 BST on 1 September it is already September's money")

    def test_in_winter_local_and_utc_months_agree(self):
        txs = [{"transaction_type": "flex event", "transaction_id": "t-1",
                "start_time": "2026-11-30T23:30:00+00:00", "end_time": "2026-12-01T00:30:00+00:00",
                "flex_kwh": -3.9, "credit_pence": 390}]
        self.assertIsNone(
            self._view(txs, datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc))["month_to_date_gbp"])
        self.assertEqual(
            self._view(txs, datetime(2026, 11, 30, 23, 45, tzinfo=timezone.utc))["month_to_date_gbp"],
            3.90)

    def test_a_withdrawal_is_not_earnings(self):
        txs = [{"transaction_type": "flex event", "transaction_id": "t-1",
                "start_time": "2026-08-14T19:00:00+00:00", "end_time": "2026-08-14T20:00:00+00:00",
                "flex_kwh": -3.8, "credit_pence": 384},
               {"transaction_type": sorted(VL.WITHDRAWAL_TYPES)[0], "transaction_id": "t-w",
                "start_time": "2026-08-15T10:00:00+00:00", "credit_pence": 1000}]
        view = self._view(txs, datetime(2026, 8, 18, 19, 0, tzinfo=timezone.utc))
        self.assertEqual(view["month_to_date_gbp"], 3.84)


class TestFinding112ALedgerFileInTheWrongShape(unittest.TestCase):

    def _load(self, obj):
        td   = _tmpdirs.mkdtemp()
        path = os.path.join(td, "vpp_ledger.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(obj, fh)
        return VL.load_ledger(path), path

    def test_an_axle_block_that_is_a_list_is_a_load_error_not_an_exception(self):
        for bad in (["oops"], "text", 7):
            with self.subTest(axle=bad):
                led, _ = self._load({"schema": 1, "axle": bad, "local": []})
                self.assertTrue(led.get("load_error"))
                self.assertIn("not an object", led["load_error"])
                self.assertTrue(VL.summarise(led)["load_error"])

    def test_a_balance_that_is_a_string_is_not_known_and_nothing_raises(self):
        led, _ = self._load({"schema": 1, "local": [],
                             "axle": {"balance": "about ninety pounds", "transactions": []}})
        self.assertTrue(led.get("load_error"))
        self.assertIsNone(led["axle"]["balance"])
        raw = VL.empty_ledger()
        raw["axle"]["balance"] = "about ninety pounds"       # handed over without load_ledger
        view = VL.summarise(raw)
        self.assertIsNone(view["lifetime_gbp"])

    def test_rows_that_are_not_lists_are_a_load_error(self):
        led, _ = self._load({"schema": 1, "local": {"a": 1}, "axle": {"transactions": "none"}})
        self.assertTrue(led.get("load_error"))
        self.assertEqual(led["local"], [])
        self.assertEqual(led["axle"]["transactions"], [])

    def test_the_plugin_will_not_merge_over_such_a_file(self):
        td   = _tmpdirs.mkdtemp()
        path = os.path.join(td, "vpp_ledger.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "axle": ["oops"], "local": []}, fh)
        with open(path, encoding="utf-8") as fh:
            before = fh.read()
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.pluginPrefs = {"axleEnabled": True}
        p.store = {}
        p._vpp_ledger_path  = MagicMock(return_value=path)
        p._vpp_ledger_cache = None
        with self.assertRaises(RuntimeError) as caught:
            p._merge_axle_payload({"transactions": [{
                "transaction_id": "tx-1", "transaction_type": "flex event",
                "start_time": "2026-09-05T18:30:00+00:00", "end_time": "2026-09-05T19:30:00+00:00",
                "flex_kwh": -3.9, "credit_pence": 390}]})
        self.assertNotIn("AttributeError", str(caught.exception))
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), before)

    def test_a_well_formed_file_loads_with_no_error(self):
        led, _ = self._load({"schema": 1, "local": [],
                             "axle": {"balance": {"total_earnings_pence": 8760},
                                      "transactions": [], "events": []}})
        self.assertFalse(led.get("load_error"))
        self.assertEqual(led["axle"]["balance"]["total_earnings_pence"], 8760)


# ============================================================
# 57 and 116: the Octopus rate caches
# ============================================================

class _OctoResp:
    def __init__(self, payload, ok=True, status=200):
        self._p = payload
        self.ok = ok
        self.status_code = status
        self.text = ""

    def json(self):
        return self._p


def _octo(**kw):
    """A client with made-up account details and no network anywhere near it."""
    api = octopus_api.OctopusAPI(api_key="k", account_id="A-TEST", mpan="1000000000001",
                                 serial="00M0", logger=MagicMock(), **kw)
    api._get_kraken_token = lambda: "tok"
    api._find_product_code = lambda key: "PRODUCT-26-01-01"
    api._build_tariff_code = lambda code: "E-1R-PRODUCT-26-01-01-F"
    return api


def _slot(day, hour, price):
    start = datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)
    return {"valid_from": start.isoformat().replace("+00:00", "Z"),
            "valid_to": (start + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
            "value_inc_vat": price}


_D1, _D2, _D4 = date(2026, 7, 14), date(2026, 7, 15), date(2026, 7, 17)


class TestFinding57RateCachesKnowWhichDayTheyHold(unittest.TestCase):

    def _tracker(self):
        api = _octo()
        api._london_today = MagicMock(return_value=_D1)
        api._fetch_current_rate  = MagicMock(return_value=21.0)
        api._fetch_rate_schedule = MagicMock(return_value=[{"value_inc_vat": 24.0}])
        self.assertEqual(api._get_tracker_rates(), {"today_p": 21.0, "tomorrow_p": 24.0})
        return api

    def test_tracker_is_asked_again_once_the_london_day_has_changed(self):
        api = self._tracker()
        api._london_today.return_value = _D2
        api._fetch_current_rate.return_value  = 24.0
        api._fetch_rate_schedule.return_value = []
        self.assertEqual(api._get_tracker_rates(), {"today_p": 24.0, "tomorrow_p": None},
                         "minutes after midnight yesterday's price was served as today's")

    def test_tracker_served_through_an_outage_gives_todays_price_not_yesterdays(self):
        api = self._tracker()
        api._london_today.return_value = _D2
        api._fetch_current_rate.return_value = None                # Octopus cannot be reached
        self.assertEqual(api._get_tracker_rates(), {"today_p": 24.0, "tomorrow_p": None})
        # and inside the two-minute debounce, with no fetch at all
        api._fetch_current_rate.reset_mock()
        self.assertEqual(api._get_tracker_rates(), {"today_p": 24.0, "tomorrow_p": None})
        api._fetch_current_rate.assert_not_called()

    def test_tracker_two_days_stale_has_no_price_to_give(self):
        api = self._tracker()
        api._london_today.return_value = _D4
        api._fetch_current_rate.return_value = None
        self.assertEqual(api._get_tracker_rates(), {"today_p": None, "tomorrow_p": None})

    def test_tracker_on_the_same_day_is_still_served_from_the_cache(self):
        api = self._tracker()
        api._fetch_current_rate.reset_mock()
        self.assertEqual(api._get_tracker_rates(), {"today_p": 21.0, "tomorrow_p": 24.0})
        api._fetch_current_rate.assert_not_called()

    def _schedule(self):
        api = _octo()
        api._london_today = MagicMock(return_value=_D1)
        api.get_current_tariff = MagicMock(return_value={
            "product_code": "PRODUCT-26-01-01", "tariff_code": "E-1R-PRODUCT-26-01-01-F"})
        by_day = {_D1: [_slot(_D1, 9, 20.0)], _D2: [_slot(_D2, 9, 22.0)]}
        api._fetch_rate_schedule = MagicMock(side_effect=lambda p, t, day: list(by_day.get(day, [])))
        first = api.get_active_rate_schedule()
        self.assertEqual(first["today_slots"], by_day[_D1])
        self.assertEqual(first["tomorrow_slots"], by_day[_D2])
        return api, by_day

    def test_the_schedule_is_asked_again_once_the_london_day_has_changed(self):
        api, by_day = self._schedule()
        api._london_today.return_value = _D2
        got = api.get_active_rate_schedule()
        self.assertEqual(got["today_slots"], by_day[_D2])
        self.assertEqual(got["tomorrow_slots"], [])

    def test_the_schedule_served_through_an_outage_is_todays_slots_dated_today(self):
        api, by_day = self._schedule()
        api._london_today.return_value = _D2
        api._fetch_rate_schedule = MagicMock(return_value=[])       # every fetch fails
        got = api.get_active_rate_schedule()
        self.assertEqual(got["today_slots"], by_day[_D2],
                         "yesterday's slots went out as today's")
        self.assertEqual(got["tomorrow_slots"], [])

    def test_a_schedule_two_days_stale_is_empty_not_wrongly_dated(self):
        api, _ = self._schedule()
        api._london_today.return_value = _D4
        api._fetch_rate_schedule = MagicMock(return_value=[])
        got = api.get_active_rate_schedule()
        self.assertEqual(got["today_slots"], [])
        self.assertEqual(got["tomorrow_slots"], [])

    def _bands(self):
        api = _octo()
        api._london_today = MagicMock(return_value=_D1)
        slots = [_slot(_D1, h, 13.0 if 1 <= h < 4 else (36.0 if 15 <= h < 18 else 22.0))
                 for h in range(24)]
        api._fetch_rate_schedule = MagicMock(return_value=slots)
        first = api._get_tou_rates(octopus_api.TARIFF_FLUX)
        self.assertEqual(first["cheap_start"], "02:00")
        return api, first

    def test_the_flux_bands_are_asked_for_again_on_a_new_day(self):
        api, _ = self._bands()
        api._london_today.return_value = _D2
        api._fetch_rate_schedule.reset_mock()
        api._get_tou_rates(octopus_api.TARIFF_FLUX)
        api._fetch_rate_schedule.assert_called_once()

    def test_the_flux_bands_survive_an_outage_however_long(self):
        """They hold no dates, and without them the 2am charge has no window."""
        api, first = self._bands()
        api._london_today.return_value = _D4
        api._fetch_rate_schedule = MagicMock(return_value=[])
        self.assertEqual(api._get_tou_rates(octopus_api.TARIFF_FLUX), first)

    def test_the_day_that_counts_is_the_london_day_in_summer_and_in_winter(self):
        """Filled at 10pm UTC and read at 11:30pm UTC: a new London day in July, not in December."""
        for filled, read, expect_refetch in (
                (datetime(2026, 7, 14, 22, 0, tzinfo=timezone.utc),
                 datetime(2026, 7, 14, 23, 30, tzinfo=timezone.utc), True),
                (datetime(2026, 12, 14, 22, 0, tzinfo=timezone.utc),
                 datetime(2026, 12, 14, 23, 30, tzinfo=timezone.utc), False)):
            with self.subTest(read=read.isoformat()):
                api = _octo()
                api._fetch_current_rate  = MagicMock(return_value=21.0)
                api._fetch_rate_schedule = MagicMock(return_value=[])
                with patch.object(octopus_api, "london_now",
                                  return_value=london_time.to_london(filled)):
                    api._get_tracker_rates()
                api._fetch_current_rate.reset_mock()
                with patch.object(octopus_api, "london_now",
                                  return_value=london_time.to_london(read)):
                    api._get_tracker_rates()
                self.assertEqual(api._fetch_current_rate.called, expect_refetch)


class TestFinding116AFailedFlexibleRateIsNotAnAnswer(unittest.TestCase):

    INFO = {"product_code": "VAR-26-01-01", "tariff_code": "E-1R-VAR-26-01-01-F"}

    def test_a_failed_read_is_not_cached_and_the_next_call_asks_again(self):
        api = _octo()
        api._fetch_current_rate = MagicMock(return_value=None)
        self.assertEqual(api._get_flexible_rate(self.INFO), {"today_p": None})
        api._rates_neg_at.clear()                       # the two-minute debounce has passed
        api._fetch_current_rate = MagicMock(return_value=27.5)
        self.assertEqual(api._get_flexible_rate(self.INFO), {"today_p": 27.5},
                         "the failure was held as the answer for half an hour")

    def test_a_failure_after_a_good_read_keeps_the_good_rate(self):
        api = _octo()
        api._fetch_current_rate = MagicMock(return_value=27.5)
        api._get_flexible_rate(self.INFO)
        api._fetch_current_rate = MagicMock(return_value=None)
        self.assertEqual(api._get_flexible_rate(self.INFO, force=True), {"today_p": 27.5})

    def test_failures_are_debounced_not_retried_on_every_call(self):
        api = _octo()
        api._fetch_current_rate = MagicMock(return_value=None)
        api._get_flexible_rate(self.INFO)
        api._get_flexible_rate(self.INFO)
        api._get_flexible_rate(self.INFO)
        self.assertEqual(api._fetch_current_rate.call_count, 1)


# ============================================================
# 58: a Happy Hour booking error that is not a refusal
# ============================================================

def _book_reply(code, message, reason=None):
    ext = {"errorCode": code, "errorDescription": message}
    if reason is not None:
        ext["reason"] = reason
    return {"data": {"bookSavingSessionsWeekendHappyHourEvent": None},
            "errors": [{"message": message,
                        "path": ["bookSavingSessionsWeekendHappyHourEvent"],
                        "extensions": ext}]}


class TestFinding58ABookingErrorNobodyHasSeen(unittest.TestCase):

    def setUp(self):
        self.api = _octo()
        self._orig = octopus_api.requests
        octopus_api.requests = MagicMock()
        self.addCleanup(setattr, octopus_api, "requests", self._orig)

    def _book(self, payload, code="EVENT_1"):
        octopus_api.requests.post.return_value = _OctoResp(payload)
        return self.api.book_happy_hour_event(code)

    def test_a_passing_backend_fault_does_not_give_the_slot_up(self):
        got = self._book(_book_reply("KT-CT-9999", "Internal server error."))
        self.assertFalse(got["ok"])
        self.assertFalse(got["permanent"], "one unknown error dropped the slot for good")

    def test_the_same_unknown_answer_three_times_running_is_taken_as_a_refusal(self):
        reply = _book_reply("OE-9999", "Something we have not seen.")
        self.assertFalse(self._book(reply)["permanent"])
        self.assertFalse(self._book(reply)["permanent"])
        third = self._book(reply)
        self.assertTrue(third["permanent"])
        self.assertIn("3 times running", third["reason"])

    def test_the_count_is_kept_for_each_slot_by_itself(self):
        reply = _book_reply("OE-9999", "Something we have not seen.")
        self._book(reply, "EVENT_1")
        self._book(reply, "EVENT_1")
        self.assertFalse(self._book(reply, "EVENT_2")["permanent"])

    def test_an_expired_token_code_drops_the_token_and_is_tried_again(self):
        self.api._kraken_token = "stale"
        got = self._book(_book_reply("KT-CT-1124", "Signature of the JWT has expired."))
        self.assertFalse(got["permanent"])
        self.assertIsNone(self.api._kraken_token)

    def test_the_refusals_that_are_known_are_still_permanent_at_once(self):
        for code, words in (("OE-1305", "Saving Sessions event not found."),
                            ("OE-1308", "Account ineligible."),
                            ("OE-7777", "This event is full."),
                            ("OE-7777", "You do not have enough tokens."),
                            ("OE-7777", "The event has ended.")):
            with self.subTest(code=code, words=words):
                self.assertTrue(self._book(_book_reply(code, words), code + words)["permanent"])


# ============================================================
# 59: nulls in the Kraken tariff reply
# ============================================================

class TestFinding59NullsInTheKrakenReply(unittest.TestCase):

    def _detect(self, payload):
        api = _octo()
        api._kraken_token = "stale"
        orig = octopus_api.requests
        octopus_api.requests = MagicMock()
        self.addCleanup(setattr, octopus_api, "requests", orig)
        octopus_api.requests.post.return_value = _OctoResp(payload)
        return api, api._detect_tariff_from_kraken()

    def test_data_null_with_errors_drops_the_dead_token(self):
        api, got = self._detect({"data": None, "errors": [{"message": "Signature has expired"}]})
        self.assertIsNone(got)
        self.assertIsNone(api._kraken_token, "the dead token was kept for the next 55 minutes")

    def test_account_null_with_errors_drops_the_dead_token(self):
        api, got = self._detect({"data": {"account": None},
                                 "errors": [{"message": "not authorised"}]})
        self.assertIsNone(got)
        self.assertIsNone(api._kraken_token)

    def test_agreements_null_with_no_errors_keeps_the_token(self):
        api, got = self._detect({"data": {"account": {"electricityAgreements": None}}})
        self.assertIsNone(got)
        self.assertEqual(api._kraken_token, "stale")

    def test_a_good_reply_is_still_classified(self):
        api, got = self._detect({"data": {"account": {"electricityAgreements": [
            {"meterPoint": {"mpan": "1000000000001"},
             "tariff": {"tariffCode": "E-1R-FLUX-IMPORT-23-02-14-F"}}]}}})
        self.assertEqual(got["tariff_key"], octopus_api.TARIFF_FLUX)
        self.assertEqual(api._kraken_token, "stale")


# ============================================================
# 60: the price for a moment already past
# ============================================================

_ACCOUNT = {"properties": [{"electricity_meter_points": [
    {"mpan": "1000000000001", "is_export": False, "agreements": [
        {"tariff_code": "E-1R-SILVER-25-04-01-F",
         "valid_from": "2025-04-01T00:00:00+01:00", "valid_to": "2026-09-17T00:00:00+01:00"},
        {"tariff_code": "E-1R-FLUX-IMPORT-23-02-14-F",
         "valid_from": "2026-09-17T00:00:00+01:00", "valid_to": None}]},
    {"mpan": "1000000000002", "is_export": True, "agreements": [
        {"tariff_code": "E-1R-FLUX-EXPORT-23-02-14-F",
         "valid_from": "2026-09-17T00:00:00+01:00", "valid_to": None}]}]}]}


class TestFinding60APastMomentIsPricedOnTheTariffOfThatDay(unittest.TestCase):

    def _api(self, account=_ACCOUNT, current=None):
        api = _octo()
        api.get_current_tariff = MagicMock(return_value=current or {
            "tariff_key": "flux", "product_code": "FLUX-IMPORT-23-02-14",
            "tariff_code": "E-1R-FLUX-IMPORT-23-02-14-F"})
        api._api_get = MagicMock(return_value=account)
        asked = []

        def _schedule(product, tariff, day):
            asked.append((product, tariff, day))
            start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - timedelta(hours=1)
            return [{"valid_from": start.isoformat(), "valid_to": (start + timedelta(days=1)).isoformat(),
                     "value_inc_vat": 26.21 if "SILVER" in product else 23.19}]
        api._fetch_rate_schedule = _schedule
        return api, asked

    def test_an_hour_before_the_switch_is_priced_on_the_tariff_before_it(self):
        api, asked = self._api()
        price = api.get_import_rate_at(datetime(2026, 9, 6, 12, 30, tzinfo=timezone.utc))
        self.assertEqual(asked[0][:2], ("SILVER-25-04-01", "E-1R-SILVER-25-04-01-F"))
        self.assertEqual(price, 26.21)

    def test_an_hour_after_the_switch_is_priced_on_flux(self):
        api, asked = self._api()
        price = api.get_import_rate_at(datetime(2026, 10, 4, 12, 30, tzinfo=timezone.utc))
        self.assertEqual(asked[0][:2], ("FLUX-IMPORT-23-02-14", "E-1R-FLUX-IMPORT-23-02-14-F"))
        self.assertEqual(price, 23.19)

    def test_the_switch_is_at_london_midnight_in_summer_time(self):
        """11:30pm UTC on the 16th is half past midnight BST on the 17th: already Flux."""
        api, asked = self._api()
        api.get_import_rate_at(datetime(2026, 9, 16, 23, 30, tzinfo=timezone.utc))
        self.assertIn("FLUX", asked[0][0])
        api.get_import_rate_at(datetime(2026, 9, 16, 22, 30, tzinfo=timezone.utc))
        self.assertIn("SILVER", asked[1][0])

    def test_a_winter_agreement_boundary_is_read_the_same_way(self):
        account = {"properties": [{"electricity_meter_points": [
            {"mpan": "1000000000001", "is_export": False, "agreements": [
                {"tariff_code": "E-1R-SILVER-25-04-01-F",
                 "valid_from": "2025-04-01T00:00:00+01:00", "valid_to": "2026-12-01T00:00:00Z"},
                {"tariff_code": "E-1R-FLUX-IMPORT-23-02-14-F",
                 "valid_from": "2026-12-01T00:00:00Z", "valid_to": None}]}]}]}
        api, asked = self._api(account)
        api.get_import_rate_at(datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc))
        self.assertIn("SILVER", asked[0][0])
        api.get_import_rate_at(datetime(2026, 12, 1, 0, 30, tzinfo=timezone.utc))
        self.assertIn("FLUX", asked[1][0])

    def test_a_forced_tariff_gives_no_price_for_a_past_moment(self):
        api, asked = self._api(current={
            "tariff_key": "agile", "product_code": "AGILE-24-10-01",
            "tariff_code": "E-1R-AGILE-24-10-01-F", "overridden": True})
        self.assertIsNone(api.get_import_rate_at(datetime(2026, 10, 4, 12, 30, tzinfo=timezone.utc)))
        self.assertEqual(asked, [])

    def test_an_account_that_cannot_be_read_gives_no_price(self):
        api, asked = self._api(account=None)
        self.assertIsNone(api.get_import_rate_at(datetime(2026, 10, 4, 12, 30, tzinfo=timezone.utc)))
        self.assertEqual(asked, [])

    def test_a_moment_no_agreement_covers_gives_no_price(self):
        api, asked = self._api()
        self.assertIsNone(api.get_import_rate_at(datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)))
        self.assertEqual(asked, [])


# ============================================================
# 114 and 115: paging, and the profile nobody called
# ============================================================

class TestFinding114PagingStaysInsideTheOctopusApi(unittest.TestCase):

    URL = octopus_api.OCTOPUS_API_BASE + "/electricity-meter-points/1000000000001/meters/00M0/consumption/"

    def _pages(self, pages):
        api = _octo()
        asked = []

        def _get(url, params=None, authenticated=False):
            asked.append(url)
            return pages.get(url)
        api._api_get = _get
        return api, asked

    def test_a_link_to_another_host_is_not_followed_and_the_read_fails(self):
        evil = "https://api.oegb-kraken.energy.example.net/v1/next?page=2"
        api, asked = self._pages({self.URL: {"results": [{"consumption": 1.0}], "next": evil},
                                  evil: {"results": [{"consumption": 99.0}], "next": None}})
        with self.assertRaises(octopus_api.OctopusApiError):
            api._paginate(self.URL, {"page_size": 100}, authenticated=True)
        self.assertEqual(asked, [self.URL], "the API key was sent to another host")

    def test_a_link_inside_the_api_is_followed(self):
        nxt = self.URL + "?page=2"
        api, asked = self._pages({self.URL: {"results": [{"consumption": 1.0}], "next": nxt},
                                  nxt: {"results": [{"consumption": 2.0}], "next": None}})
        got = api._paginate(self.URL, {"page_size": 100}, authenticated=True)
        self.assertEqual([r["consumption"] for r in got], [1.0, 2.0])

    def test_a_missing_later_page_is_a_failure_not_a_short_list(self):
        nxt = self.URL + "?page=2"
        api, _ = self._pages({self.URL: {"results": [{"consumption": 1.0}], "next": nxt}})
        with self.assertRaises(octopus_api.OctopusApiError):
            api._paginate(self.URL, {"page_size": 100}, authenticated=True)

    def test_nothing_at_the_first_address_is_still_an_empty_answer(self):
        api, _ = self._pages({})
        self.assertEqual(api._paginate(self.URL, {"page_size": 100}, authenticated=True), [])

    def test_a_day_total_is_unknown_not_smaller_when_a_page_is_refused(self):
        evil = "https://elsewhere.example.net/v1/next"
        api, _ = self._pages({})
        pages = {"first": {"results": [{"consumption": 1.0,
                                        "interval_start": "2026-10-04T00:00:00+01:00",
                                        "interval_end": "2026-10-04T00:30:00+01:00"}],
                           "next": evil}}
        api._api_get = lambda url, params=None, authenticated=False: pages["first"]
        self.assertIsNone(api._sum_consumption_for_date(self.URL, "2026-10-04"))


class TestFinding115TheUnusedUtcProfileIsGone(unittest.TestCase):

    def test_the_client_no_longer_offers_a_profile_indexed_by_utc_hour(self):
        api = _octo()
        self.assertFalse(hasattr(api, "get_consumption_profile"))
        self.assertFalse(hasattr(api, "_fetch_consumption_profile"))

    def test_the_default_shape_the_plugin_does_use_is_still_there(self):
        shape = octopus_api.OctopusAPI._default_consumption_profile()
        self.assertEqual(len(shape), 48)


# ============================================================
# 62: the export price read at the minute it is wanted
# ============================================================

def _export_day_slots(day):
    """One made-up Flux export day in UTC: 9p from 2am to 5am, 28p from 4pm to 7pm, else 15p."""
    def at(h):
        return london_time.london_localise(datetime(day.year, day.month, day.day, h)).astimezone(timezone.utc)
    edges = [(0, 2, 15.0), (2, 5, 9.0), (5, 16, 15.0), (16, 19, 28.0), (19, 23, 15.0)]
    return [{"valid_from": at(a).isoformat(), "valid_to": at(b).isoformat(), "value_inc_vat": p}
            for a, b, p in edges]


class TestFinding62TheExportPriceIsReadAtTheMinute(unittest.TestCase):

    def _plugin(self, day):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.debug = False
        p.store["flux_account_evidence"] = {"export": {"tariff_key": "flux"},
                                            "import": {"tariff_key": "flux"}}
        p.store["flux_export_slots"] = _export_day_slots(day)
        # What the half-hourly refresh left behind at ten to four: the day band.
        p.latest_rates_data = {"export_rate_p": 15.0}
        return p

    def _snapshot(self, p):
        from battery_manager import TariffData
        p.latest_forecast_data = {}
        p.store.update({"export_active": False, "vpp_active": False,
                        "solar_overflow_active": False, "solar_overflow_charge_cap_w": 0,
                        "import_active": False, "import_scheduled_time": None})
        tariff = TariffData(tariff_key=octopus_api.TARIFF_FLUX, today_rate_p=24.4,
                            cheap_start="02:00", cheap_end="05:00")
        for name, value in (("_event_cover", None), ("_compute_vpp_export_by_date", (0.0, 0.0)),
                            ("_saving_session_window", None), ("_happy_hour_window", None),
                            ("_next_happy_hour_today", (None, 0.0)), ("_dawn_target_pct", 15.0),
                            ("_policy_discharge_floor_pct", 15.0), ("_wear_p_per_kwh", 2.0),
                            ("_flux_owns_cheap_window", False), ("_cheap_window_minimum_pct", 0.0),
                            ("_build_tariff_data", tariff), ("_day_profiles", {}),
                            ("_vpp_flux_carries", False), ("_home_today_measured_kwh", None)):
            setattr(p, name, MagicMock(return_value=value))
        return p._build_manager_snapshot(40.0, False, 0.0)

    def test_ten_past_four_reads_the_peak_band_in_winter_and_in_summer(self):
        for day in (date(2026, 12, 8), date(2026, 7, 14)):
            with self.subTest(day=day.isoformat()):
                p = self._plugin(day)
                ten_past_four = london_time.london_localise(
                    datetime(day.year, day.month, day.day, 16, 10))
                with _Frozen(ten_past_four.astimezone(timezone.utc)):
                    self.assertEqual(self._snapshot(p).export_rate_p, 28.0,
                                     "the manager still reasoned with the band before 4pm")
                    self.assertEqual(p._export_rate_live_p(), 28.0)
                    self.assertEqual(p.latest_rates_data["export_rate_p"], 15.0)

    def test_ten_past_seven_is_back_on_the_day_band(self):
        day = date(2026, 12, 8)
        p = self._plugin(day)
        p.latest_rates_data = {"export_rate_p": 28.0}          # refreshed at ten to seven
        with _Frozen(datetime(2026, 12, 8, 19, 10, tzinfo=timezone.utc)):
            self.assertEqual(self._snapshot(p).export_rate_p, 15.0)

    def test_a_flat_export_tariff_still_reads_what_the_refresh_published(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.latest_rates_data = {"export_rate_p": 12.0}
        self.assertEqual(p._export_rate_live_p(), 12.0)

    def test_a_reader_gets_a_price_even_when_the_working_out_fails(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.latest_rates_data = {"export_rate_p": 12.0}
        p._export_rate_now_p = MagicMock(side_effect=RuntimeError("no"))
        self.assertEqual(p._export_rate_live_p(), 12.0)


# ============================================================
# 63: a banded day with no price of its own
# ============================================================

_SETTLE_NOW = london_time.london_localise(datetime(2026, 12, 6, 12, 0))


def _hist_day(offset):
    return (_SETTLE_NOW - timedelta(days=offset)).strftime("%Y-%m-%d")


def _hist_row(offset, **extra):
    row = {"date": _hist_day(offset), "grid_import_kwh": 25.0, "grid_export_kwh": 3.0,
           "rate_today_p": 24.4, "import_rate_basis": "weighted",
           "export_rate_p": 15.0, "export_rate_basis": "weighted",
           "elec_standing_p_day": 61.5}
    row.update(extra)
    return row


def _write_hist(folder, rows):
    with open(os.path.join(folder, "daily_history.json"), "w", encoding="utf-8") as fh:
        json.dump(rows, fh)


def _read_hist(folder):
    with open(os.path.join(folder, "daily_history.json"), encoding="utf-8") as fh:
        return json.load(fh)


class _LedgerOnTheCheapBand:
    """An Octopus client with no gas meter whose ledger was cached at 3am: 13p."""

    gas_mprn = gas_serial = ""

    def __init__(self):
        self.asked = []

    def get_account_financials(self, force=False):
        return {"elec": {"standing_p": 61.5, "unit_p": 13.0}, "export": {"unit_p": 9.0}}

    def get_import_kwh_for_date(self, date_str):
        self.asked.append(date_str)
        return {"kwh": 20.0, "slots": 48, "complete": True}


_LEDGER = {"elec_standing_p": 61.5, "elec_unit_p": 13.0, "gas_unit_p": 0.0,
           "gas_standing_p": 0.0, "export_p": 9.0}


class TestFinding63ABandedDayWithNoPriceOfItsOwn(unittest.TestCase):

    def _econ(self, rows):
        folder = _tmpdirs.mkdtemp()
        _write_hist(folder, rows)
        octo = _LedgerOnTheCheapBand()
        E = economics.Economics(folder, octopus=octo, now_fn=lambda: _SETTLE_NOW)
        E.logger = MagicMock()
        return E, octo, folder

    def test_it_is_not_priced_at_whichever_band_the_ledger_happens_to_hold(self):
        row = _hist_row(2, rate_today_p=None, import_rate_basis="estimated")
        self.assertIsNone(economics.Economics._settled_cost_fields(row, 20.0, 0.0, None, _LEDGER),
                          "20 kWh were about to be frozen at the 3am price for the whole day")

    def test_a_row_from_before_bases_were_kept_still_settles_on_the_ledger(self):
        old = {"date": _hist_day(2), "grid_export_kwh": 3.0}
        got = economics.Economics._settled_cost_fields(old, 20.0, 0.0, None, _LEDGER)
        self.assertTrue(got["cost_settled"])
        self.assertEqual(got["elec_unit_cost_gbp"], 2.6)

    def test_an_estimated_day_that_does_carry_a_rate_settles_on_it(self):
        row = _hist_row(2, rate_today_p=22.0, import_rate_basis="estimated")
        got = economics.Economics._settled_cost_fields(row, 20.0, 0.0, None, _LEDGER)
        self.assertEqual(got["elec_unit_cost_gbp"], 4.4)

    def test_the_settle_leaves_it_alone_does_not_ask_octopus_and_says_so_once(self):
        E, octo, folder = self._econ([
            _hist_row(3),
            _hist_row(2, rate_today_p=None, import_rate_basis="estimated")])
        E._settle_whole_house_costs()
        E._settle_whole_house_costs()
        rows = {r["date"]: r for r in _read_hist(folder)}
        self.assertTrue(rows[_hist_day(3)].get("cost_settled"))
        self.assertFalse(rows[_hist_day(2)].get("cost_settled"))
        self.assertNotIn(_hist_day(2), octo.asked, "a request was spent on a day that cannot be priced")
        said = [str(c.args[0]) for c in E.logger.info.call_args_list if "no import price" in str(c.args[0])]
        self.assertEqual(len(said), 1, said)
        self.assertIn("4 December", said[0])

    def test_the_card_for_it_shows_the_bill_as_unknown_not_at_the_ledgers_band(self):
        row = _hist_row(1, rate_today_p=None, import_rate_basis="estimated")
        card = economics.Economics._wh_provisional_from_row(
            row, 61.5, 0.0, 0.0, None, 13.0, has_gas=False)
        self.assertTrue(card["rate_missing"])
        self.assertIsNone(card["bill_gbp"])
        priced = economics.Economics._wh_provisional_from_row(
            _hist_row(1), 61.5, 0.0, 0.0, None, 13.0, has_gas=False)
        self.assertFalse(priced["rate_missing"])

    def test_the_week_and_the_year_leave_it_out_and_count_one_day_fewer(self):
        """Today's price is not that day's price: its import cost is left out, and "days"
        says so. (Batch H keeps the day's export income and standing charge in the
        totals; test_review_2026_12_06_followup pins that.)"""
        E, _, _ = self._econ([_hist_row(3, home_kwh=20.0),
                              _hist_row(2, home_kwh=20.0, rate_today_p=None,
                                        import_rate_basis="estimated")])
        week = E._period_economics_summary(15.0, 13.0)["week"]
        self.assertEqual(week["days"], 1)
        self.assertEqual(week["import_total_gbp"], 6.1)             # 25 kWh at 24.4p, one day
        months = E._calendar_months_summary(15.0, 13.0, year=2026)
        self.assertEqual(months["months"][11]["days"], 1)

    def _plugin(self, rows):
        p = DE._mk(_tmpdirs.mkdtemp())
        _write_hist(p.data_dir, rows)
        return p

    def test_once_the_half_hours_exist_the_day_is_priced_and_then_settles(self):
        p = self._plugin([_hist_row(2, rate_today_p=None, import_rate_basis="estimated")])
        p._banded_rate_for_day = MagicMock(return_value=(21.37, "weighted"))
        with patch.object(plugin, "log") as said:
            self.assertEqual(p._reprice_provisional_days(), 1)
            self.assertEqual(p._reprice_provisional_days(), 0, "priced twice")
        row = _read_hist(p.data_dir)[0]
        self.assertEqual(row["rate_today_p"], 21.37)
        self.assertEqual(row["import_rate_basis"], "weighted")
        self.assertNotIn("0.00p", _logged(said), "a missing price was written up as 0p")
        self.assertIn("21.37p", _logged(said))

    def test_a_day_already_frozen_at_the_ledgers_band_is_put_right_once(self):
        frozen = _hist_row(2, rate_today_p=None, import_rate_basis="estimated",
                           cost_settled=True, import_kwh_octo=20.0, elec_unit_cost_gbp=2.6,
                           elec_standing_gbp=0.62, gas_unit_cost_gbp=0.0, gas_standing_gbp=0.0,
                           whole_house_bill_gbp=3.22, export_revenue_gbp=0.45,
                           wh_net_gbp=-2.77, covered=False)
        p = self._plugin([frozen])
        p._banded_rate_for_day = MagicMock(return_value=(21.37, "weighted"))
        with patch.object(plugin, "log"):
            p._reprice_provisional_days()
            first = _read_hist(p.data_dir)[0]
            p._reprice_provisional_days()
        self.assertEqual(first["elec_unit_cost_gbp"], 4.27)
        self.assertEqual(first["whole_house_bill_gbp"], 4.89)
        self.assertEqual(_read_hist(p.data_dir)[0], first, "the second run changed the day again")

    def test_while_the_half_hours_are_still_missing_it_stays_as_it_is(self):
        rows = [_hist_row(2, rate_today_p=None, import_rate_basis="estimated")]
        p = self._plugin(rows)
        p._banded_rate_for_day = MagicMock(return_value=(None, "no series"))
        with patch.object(plugin, "log"):
            self.assertEqual(p._reprice_provisional_days(), 0)
        self.assertEqual(_read_hist(p.data_dir), rows)

    def test_an_estimated_export_day_keeps_the_figure_it_was_given(self):
        """Only a day with NO price is tried again; an estimate that has one stands."""
        rows = [_hist_row(2, export_rate_p=15.0, export_rate_basis="estimated")]
        p = self._plugin(rows)
        p._banded_rate_for_day = MagicMock(return_value=(19.0, "weighted"))
        with patch.object(plugin, "log"):
            self.assertEqual(p._reprice_provisional_days(), 0)
        self.assertEqual(_read_hist(p.data_dir), rows)


# ============================================================
# 64: what the battery loses is paid for by what is left in it
# ============================================================

_HC_CAP = 35.04


def _hc_run(led, t, seconds, soc, kept=1.0, coarse=None, step=10, **flow):
    """Constant flows for `seconds`. The state of charge moves by `kept` of the
    battery power while charging, and by 1/`kept` of it while discharging;
    `coarse` rounds what is reported down to that many percent."""
    end = t + seconds
    while t < end:
        t += step
        moved = flow["batt_w"] * step / 3600.0 / 1000.0 / _HC_CAP * 100.0
        soc += moved * kept if moved > 0 else moved / kept
        shown = soc if coarse is None else (soc // coarse) * coarse
        led.step(t, soc_pct=shown, capacity_kwh=_HC_CAP, **flow)
    return t, soc


def _hc_ledger(soc_pct, price_p):
    kwh = _HC_CAP * soc_pct / 100.0
    led = HC.HouseCostLedger({"version": 1, "pool_kwh": kwh, "pool_cost_p": kwh * price_p})
    led.step(0, 0, 0, 0, soc_pct, _HC_CAP, price_p)            # starts the clock
    return led, kwh * price_p


class TestFinding64ChargingLossesStayInTheBatterysPrice(unittest.TestCase):

    def test_a_grid_charge_that_loses_a_twentieth_makes_the_energy_dearer(self):
        """15% of 35.04 kWh (5.256 kWh) at 15p, then 3 hours at 7.5 kW from the
        grid at 15p (22.5 kWh, 337.5p) of which the battery keeps 95% (21.375 kWh).
        The pool holds 26.631 kWh that cost 78.84p + 337.5p = 416.34p: 15.63p a kWh,
        where keeping the price said 15p and dropped the 16.9p the loss cost."""
        led, seeded = _hc_ledger(15.0, 15.0)
        _hc_run(led, 0, 3 * 3600, 15.0, kept=0.95, grid_w=8000, batt_w=7500,
                home_w=500, rate_p=15.0)
        self.assertAlmostEqual(led.pool_kwh, 26.631, places=2)
        self.assertAlmostEqual(led.pool_cost_p, 416.34, delta=0.5)
        self.assertAlmostEqual(led.battery_price_p(), 15.63, places=1)
        self.assertGreater(led.battery_price_p(), 15.5)

    def test_every_penny_put_into_the_battery_is_in_it_or_was_charged_to_the_house(self):
        led, seeded = _hc_ledger(15.0, 15.0)
        t, soc = _hc_run(led, 0, 3 * 3600, 15.0, kept=0.95, grid_w=7500, batt_w=7500,
                         home_w=0, rate_p=15.0)
        paid_in = seeded + 22.5 * 15.0
        t, soc = _hc_run(led, t, 6 * 3600, soc, kept=0.95, grid_w=0, batt_w=-2000,
                         home_w=2000, rate_p=25.0)
        self.assertAlmostEqual(led.pool_cost_p + led.house_cost_p, paid_in, delta=0.01)
        # 12 kWh reached the house for 12.63 kWh out of the battery, each priced
        # above the 15p it was bought at.
        self.assertGreater(led.house_cost_p / led.house_kwh, 15.5)

    def test_a_reading_that_moves_in_whole_percents_does_not_push_the_price_up(self):
        """A charge with no loss at one price must stay at that price however
        coarsely the state of charge is reported (0.35 kWh a step at 1%)."""
        for coarse in (0.1, 1.0):
            with self.subTest(step_percent=coarse):
                led, _ = _hc_ledger(15.0, 15.0)
                _hc_run(led, 0, 3 * 3600, 15.0, coarse=coarse, grid_w=7500, batt_w=7500,
                        home_w=0, rate_p=15.0)
                self.assertAlmostEqual(led.battery_price_p(), 15.0, delta=0.25)

    def test_charge_that_ebbs_away_with_nothing_flowing_keeps_its_cost(self):
        led, seeded = _hc_ledger(50.0, 15.0)
        soc, t = 50.0, 0
        for _ in range(360):                                   # an hour, 0.3% lost
            t += 10
            soc -= 0.3 / 360
            led.step(t, 0, 0, 0, soc, _HC_CAP, 15.0)
        self.assertAlmostEqual(led.pool_cost_p, seeded, places=3)
        self.assertGreater(led.battery_price_p(), 15.0)

    def test_a_jump_in_the_reading_is_not_called_a_loss(self):
        """10% (3.5 kWh) gone between two readings ten seconds apart is the reading,
        not the battery: the price stays where it was."""
        led, _ = _hc_ledger(60.0, 15.0)
        led.step(10, 0, 0, 0, 50.0, _HC_CAP, 15.0)
        self.assertAlmostEqual(led.battery_price_p(), 15.0, places=6)
        led.step(20, 0, 0, 0, 60.0, _HC_CAP, 15.0)
        self.assertAlmostEqual(led.battery_price_p(), 15.0, places=6)

    def test_energy_that_arrived_while_nobody_was_reading_takes_the_pools_price(self):
        led, _ = _hc_ledger(30.0, 15.0)
        led.step(HC.MAX_STEP_S + 60, 0, 0, 0, 80.0, _HC_CAP, 25.0)   # a restart mid-charge
        self.assertAlmostEqual(led.pool_kwh, _HC_CAP * 0.8, places=6)
        self.assertAlmostEqual(led.battery_price_p(), 15.0, places=6)
        led.step(HC.MAX_STEP_S + 70, 0, 0, 0, 80.0, _HC_CAP, 25.0)
        self.assertAlmostEqual(led.battery_price_p(), 15.0, places=6)


# ============================================================
# 71: an export figure that covers only part of a day
# ============================================================

class TestFinding71APartDaysExportIsNotCompared(unittest.TestCase):

    NOW = london_time.london_localise(datetime(2026, 7, 20, 9, 0))

    def _day(self, offset):
        return (self.NOW.date() - timedelta(days=offset)).strftime("%Y-%m-%d")

    def _sync(self, rows, octopus_kwh=10.0):
        p = DE._mk(_tmpdirs.mkdtemp())
        _write_hist(p.data_dir, rows)
        p.octopus = MagicMock()
        p.octopus.api_key = "k"
        p.octopus.get_export_kwh_for_date.return_value = {"kwh": octopus_kwh, "slots": 48}
        p.export_mpan, p.export_serial = "1000000000002", "00M0"
        with patch.object(plugin, "_london_now", return_value=self.NOW):
            return p, p._compute_export_sync(force=True)

    def _rows(self, **late_day):
        rows = [{"date": self._day(n), "grid_export_kwh": 10.0,
                 "energy_sources": {"gridExport": "midnight"}} for n in range(3, 10)]
        rows[2].update(late_day)                       # five days back
        return rows

    def test_a_day_anchored_late_is_marked_partial_and_left_out_of_the_sums(self):
        _, got = self._sync(self._rows(grid_export_kwh=4.0, energy_partial=True,
                                       energy_sources={"gridExport": "late"}))
        by_date = {r["date"]: r for r in got["rows"]}
        late = by_date[self._day(5)]
        self.assertEqual(late["status"], "partial", "a 4 kWh part-day read as 60% drift")
        self.assertIsNone(late["diff_pct"])
        self.assertEqual(late["sigen_kwh"], 4.0)
        self.assertEqual(late["octopus_kwh"], 10.0)
        s = got["summary"]
        self.assertEqual(s["days_compared"], 6)
        self.assertEqual(s["days_partial"], 1)
        self.assertEqual(s["avg_diff_pct"], 0.0)
        self.assertTrue(s["all_within_tolerance"])
        self.assertEqual(s["worst"]["diff_pct"], 0.0)

    def test_a_day_whose_export_counter_was_never_read_is_partial_too(self):
        _, got = self._sync(self._rows(grid_export_kwh=0.0,
                                       energy_sources={"gridExport": "absent"}))
        self.assertEqual({r["date"]: r for r in got["rows"]}[self._day(5)]["status"], "partial")

    def test_a_day_late_on_another_counter_only_is_still_compared(self):
        _, got = self._sync(self._rows(energy_partial=True,
                                       energy_sources={"gridExport": "midnight", "pv": "late"}))
        self.assertEqual(got["summary"]["days_compared"], 7)
        self.assertEqual(got["summary"]["days_partial"], 0)

    def test_a_real_drift_on_a_whole_day_is_still_reported(self):
        _, got = self._sync(self._rows(grid_export_kwh=8.0))
        self.assertEqual({r["date"]: r for r in got["rows"]}[self._day(5)]["status"], "drift")
        self.assertFalse(got["summary"]["all_within_tolerance"])

    def test_a_record_with_no_export_figure_is_no_record_not_nought(self):
        rows = self._rows()
        del rows[2]["grid_export_kwh"]
        _, got = self._sync(rows)
        row = {r["date"]: r for r in got["rows"]}[self._day(5)]
        self.assertEqual(row["status"], "no_sigen_record")
        self.assertIsNone(row["sigen_kwh"])

    def test_the_daily_line_says_how_many_days_were_left_out(self):
        p, got = self._sync(self._rows(grid_export_kwh=4.0,
                                       energy_sources={"gridExport": "late"}))
        p._compute_export_sync = MagicMock(return_value=got)
        del p._log_export_sync_summary                         # the real one
        with patch.object(plugin, "log") as said:
            p._log_export_sync_summary()
        line = _logged(said)
        self.assertNotIn("DRIFT", line)
        self.assertIn("One day was left out", line)


# ============================================================
# 74: a day with the house empty is not an ordinary day
# ============================================================

class TestFinding74AwayDaysAreMarkedAndLeftOut(unittest.TestCase):

    def test_a_day_the_house_was_empty_for_any_part_of_is_recorded_as_away(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.store.update({"away_active": False, "away_warned": False,
                        "away_profile_count": [0] * 48, "home_profile_count": [0] * 48})
        p._refresh_consumption_profile = MagicMock()
        p._is_away = MagicMock(return_value=True)                  # away in the morning
        with patch.object(plugin, "log"):
            p._refresh_away_state()
            p._is_away.return_value = False                         # home by the evening
            p._refresh_away_state()
            self.assertFalse(p.store["away_active"])
            p._write_daily_history(DE.D1)
        self.assertIs(_read_hist(p.data_dir)[-1]["away"], True)
        self.assertFalse(p.store["away_seen_today"], "the flag was carried into the next day")

    def test_an_ordinary_day_is_recorded_as_not_away(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        with patch.object(plugin, "log"):
            p._write_daily_history(DE.D1)
        self.assertIs(_read_hist(p.data_dir)[-1]["away"], False)

    def test_a_house_still_empty_at_midnight_starts_the_next_day_as_away(self):
        p = DE._mk(_tmpdirs.mkdtemp(), store={"away_active": True, "away_seen_today": True})
        with patch.object(plugin, "log"):
            p._write_daily_history(DE.D1)
        self.assertTrue(p.store["away_seen_today"])

    def test_the_flag_comes_back_after_a_restart_on_the_same_day(self):
        tmp = _tmpdirs.mkdtemp()
        p = DE._mk(tmp, store={"away_seen_today": True})
        with patch.object(plugin, "_local_today_str", return_value=DE.D1), \
                patch.object(plugin, "log"):
            p._save_accumulators_locked(os.path.join(tmp, "accumulators.json"))
            q = DE._mk(tmp)
            q._load_accumulators()
        self.assertIs(q.store["away_seen_today"], True)

    @staticmethod
    def _history(today, away_weeks):
        """18 weeks: Tue-Fri at 20 kWh and Saturdays at 24 kWh, except that the
        Tue-Fri days of the first `away_weeks` weeks were 5 kWh with the house empty."""
        rows, day = [], today - timedelta(days=126)
        while day < today:
            week = (day - (today - timedelta(days=126))).days // 7
            if day.weekday() in (1, 2, 3, 4):
                if week < away_weeks:
                    rows.append({"date": day.isoformat(), "home_kwh": 5.0, "away": True})
                else:
                    rows.append({"date": day.isoformat(), "home_kwh": 20.0, "away": False})
            elif day.weekday() == 5:
                rows.append({"date": day.isoformat(), "home_kwh": 24.0})
            day += timedelta(days=1)
        return rows

    def test_away_days_do_not_drag_the_tue_fri_reference_down(self):
        """Saturday is 24 kWh against a 20 kWh Tue-Fri mean: 1.2. With 16 empty-house
        days at 5 kWh counted in, the mean reads 16.7 and Saturday 1.44."""
        today = date(2026, 12, 8)
        p = DE._mk(_tmpdirs.mkdtemp())
        _write_hist(p.data_dir, self._history(today, away_weeks=4))
        with patch.object(plugin, "_local_today_str", return_value=today.isoformat()), \
                patch.object(plugin, "log"):
            _mon, sat, _sun = p._measured_day_uplifts()
        self.assertAlmostEqual(sat, 1.2, places=3)

    def test_away_days_are_not_offered_as_days_to_take_a_shape_from(self):
        today = date(2026, 12, 8)
        p = DE._mk(_tmpdirs.mkdtemp())
        p.store.update({"day_shapes": {}, "day_shape_days": {}})
        sundays = [today - timedelta(days=2 + 7 * k) for k in range(8)]
        _write_hist(p.data_dir, [{"date": d.isoformat(), "home_kwh": 26.0, "away": k < 2}
                                 for k, d in enumerate(sundays)])
        offered = []

        def day_shape(rows, dates, group, tz, min_days):
            offered.append(set(dates))
            return None, 0
        shaper = MagicMock()
        shaper.day_shape.side_effect = day_shape
        with _Frozen(datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)), \
                patch.object(plugin, "_day_shape", shaper), patch.object(plugin, "log"):
            p._refresh_day_shapes()
        self.assertTrue(offered)
        self.assertEqual(offered[0], set(sundays[2:]))


# ============================================================
# 75: an hour the default model did not send
# ============================================================

class TestFinding75TheBlendFillsAnHourTheRawSeriesLacks(unittest.TestCase):

    DAY = "2026-07-14"

    def _key(self, hour):
        return f"{self.DAY} {hour:02d}:00:00"

    def _blend(self):
        """A blended day of 30 kWh: 3 kWh an hour from 8am to 5pm."""
        hourly = {self._key(h): (3.0 if 8 <= h < 18 else 0.0) for h in range(24)}
        return {"hourly": hourly, "total": 30.0, "models": ["a", "b"]}

    def test_the_missing_hour_is_filled_and_the_hours_add_up_to_the_blend(self):
        """The default model sent nothing for noon, so the raw bucket has nine
        daytime hours of 2 kWh: raw total 18 kWh, factor 30/18. Every blended hour
        is 3 kWh, so each bucket hour becomes 1.8 kWh and all ten sum to 18 kWh:
        bucket x factor is 30 kWh. Left unfilled the nine summed to 16.2 kWh, 27 kWh
        after the factor, 3 kWh (the noon hour) short."""
        bucket = {self._key(h): (2000 if 8 <= h < 18 else 0) for h in range(24) if h != 12}
        raw_total = sum(bucket.values()) / 1000.0
        factor = OM.OpenMeteoForecast._apply_blend(bucket, raw_total, self._blend())
        self.assertAlmostEqual(factor, 30.0 / 18.0, places=6)
        self.assertEqual(bucket.get(self._key(12)), 1800)
        self.assertAlmostEqual(sum(bucket.values()) / 1000.0 * factor, 30.0, places=2)
        self.assertAlmostEqual(sum(bucket.values()) / 1000.0, raw_total, places=3)

    def test_a_complete_raw_series_is_rewritten_exactly_as_before(self):
        bucket = {self._key(h): (2000 if 8 <= h < 18 else 0) for h in range(24)}
        factor = OM.OpenMeteoForecast._apply_blend(bucket, 20.0, self._blend())
        self.assertAlmostEqual(factor, 1.5, places=6)
        self.assertEqual(bucket, {self._key(h): (2000 if 8 <= h < 18 else 0) for h in range(24)})

    def test_no_blend_or_too_little_raw_leaves_the_bucket_alone(self):
        bucket = {self._key(12): 100}
        self.assertIsNone(OM.OpenMeteoForecast._apply_blend(bucket, 0.1, self._blend()))
        self.assertIsNone(OM.OpenMeteoForecast._apply_blend(bucket, 20.0, None))
        self.assertEqual(bucket, {self._key(12): 100})


# ============================================================
# 126: a forecast from only some of the arrays
# ============================================================

class TestFinding126APartialForecastIsNotTheDaysForecast(unittest.TestCase):

    TODAY = "2026-07-14"

    def _fc(self, kwh, status="OK", ok=4, total=4):
        return {"forecastDate": self.TODAY, "forecastStatus": status, "todayKwh": kwh,
                "correctedTomorrowKwh": 20.0, "arrays_ok": ok, "arrays_total": total}

    def _plugin(self):
        p = DE._mk(_tmpdirs.mkdtemp())
        p.debug = False
        p.forecast = MagicMock()
        p._update_forecast_device = MagicMock()
        return p

    def _fetch(self, p, payload):
        p.forecast.fetch_forecast.return_value = payload
        with patch.object(plugin, "log"):
            p._refresh_forecast()

    def test_a_partial_fetch_does_not_replace_the_whole_one_kept_for_the_day(self):
        p = self._plugin()
        self._fetch(p, self._fc(42.0))
        self._fetch(p, self._fc(30.5, status="Partial 3/4", ok=3))
        self.assertEqual(p.store["forecast_kwh_by_date"][self.TODAY], 42.0)
        self.assertEqual(p._forecast_kwh_for(self.TODAY), 42.0,
                         "the day was about to be recorded with three arrays' total")
        self.assertFalse(p._forecast_for_day_is_partial(self.TODAY))

    def test_a_short_array_count_counts_as_partial_whatever_the_status_says(self):
        p = self._plugin()
        self._fetch(p, self._fc(30.5, status="OK", ok=3))
        self.assertNotIn(self.TODAY, p.store.get("forecast_kwh_by_date") or {})

    def test_the_day_is_kept_and_recorded_on_the_open_sky_figure(self):
        # 5.153.0: with the shade grid todayKwh is the shaded raw total. The
        # bank-first threshold and the history were measured on open-sky kWh.
        p = self._plugin()
        fc = dict(self._fc(36.0), openSkyTodayKwh=41.5)
        self._fetch(p, fc)
        self.assertEqual(p.store["forecast_kwh_by_date"][self.TODAY], 41.5)
        self.assertEqual(p._forecast_kwh_for(self.TODAY), 41.5)      # live, whole, today's
        p.latest_forecast_data = dict(fc, forecastDate="2026-07-13")
        self.assertEqual(p._forecast_kwh_for(self.TODAY), 41.5)      # the one kept
        p.store["forecast_kwh_by_date"] = {}
        self.assertEqual(p._forecast_kwh_for(self.TODAY), 41.5)      # the last resort

    def test_a_whole_fetch_later_in_the_day_is_kept(self):
        p = self._plugin()
        self._fetch(p, self._fc(30.5, status="Partial 3/4", ok=3))
        self._fetch(p, self._fc(41.0))
        self.assertEqual(p._forecast_kwh_for(self.TODAY), 41.0)

    def test_a_day_with_only_partial_fetches_records_the_figure_and_says_it_is_partial(self):
        p = self._plugin()
        self._fetch(p, self._fc(30.5, status="Partial 3/4", ok=3))
        self.assertEqual(p._forecast_kwh_for(self.TODAY), 30.5)
        self.assertTrue(p._forecast_for_day_is_partial(self.TODAY))
        p.store["today_date"] = self.TODAY
        with patch.object(plugin, "log"):
            p._write_daily_history(self.TODAY)
        row = _read_hist(p.data_dir)[-1]
        self.assertEqual(row["pv_forecast_kwh"], 30.5)
        self.assertIs(row["pv_forecast_partial"], True)

    def test_an_ordinary_day_is_recorded_as_not_partial(self):
        p = self._plugin()
        self._fetch(p, self._fc(42.0))
        with patch.object(plugin, "log"):
            p._write_daily_history(self.TODAY)
        self.assertIs(_read_hist(p.data_dir)[-1]["pv_forecast_partial"], False)


if __name__ == "__main__":
    unittest.main()
