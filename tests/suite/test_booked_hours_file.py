"""booked_free_hours.json: the booked Happy Hours the report scripts read (5.152.1)."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from test_happy_hour_plugin import LONDON, THURSDAY, _mk, _slot_events, plugin


def _poll(events, codes=(), extra=None):
    p = _mk(prefs={"happyHourAutoBook": False})
    p.data_dir = tempfile.mkdtemp()
    p.store["happy_hour_booked_codes"] = list(codes)
    p.octopus.get_saving_sessions.return_value = {
        "has_joined": True, "token_balance": 5, "events": events, **(extra or {})}
    p.store.update({"saving_sessions_notified": [e["id"] for e in events],
                    "saving_sessions_join_refused": []})
    plugin.Plugin._check_saving_sessions(p)
    with open(os.path.join(p.data_dir, "booked_free_hours.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _events():
    day = (datetime.now(timezone.utc) + timedelta(days=3)).astimezone(LONDON).date()
    return _slot_events(day=day)


class TestBookedHoursFile(unittest.TestCase):

    def test_a_booking_the_feed_does_not_show_yet_is_written(self):
        events = _events()
        out = _poll(events, codes=[events[0]["code"]])
        self.assertEqual([s["code"] for s in out["slots"]], [events[0]["code"]])
        self.assertEqual(out["slots"][0]["start"], events[0]["start_at"].isoformat())
        self.assertEqual(out["version"], 1)

    def test_a_slot_booked_outside_the_plugin_is_written(self):
        events = _events()
        events[2]["joined"] = True
        self.assertEqual([s["code"] for s in _poll(events)["slots"]], [events[2]["code"]])

    def test_the_time_written_is_when_the_data_was_fetched(self):
        when = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
        out = _poll(_events(), extra={"fetched_at": when.timestamp()})
        self.assertEqual(out["checkedAt"], when.isoformat())

    def test_nothing_booked_writes_an_empty_list(self):
        self.assertEqual(_poll(_events())["slots"], [])

    def test_a_slot_long_over_is_left_out(self):
        day = (datetime.now(timezone.utc) - timedelta(days=4)).astimezone(LONDON).date()
        events = _slot_events(day=day)
        events[0]["joined"] = True
        self.assertEqual(_poll(events)["slots"], [])


def _listed(events, *which):
    """A fresh reply in which Octopus lists only these slots."""
    out = [dict(e, joined=False) for e in events]
    for i in which:
        out[i]["joined"] = True
    return out


class TestMovedAndCancelledSlots(unittest.TestCase):
    """5.152.2: once Octopus has listed a slot, its list is the answer."""

    def setUp(self):
        self.p = _mk()
        self.events = _events()
        self.first = self.events[0]["code"]
        self.p.store["happy_hour_booked_codes"] = [self.first]

    def _apply(self, data, history=({"id": 1},)):
        data["history"] = list(history)
        self.p._apply_local_happy_hour_bookings(data)
        return [e["code"] for e in data["events"] if e["joined"]]

    def test_not_listed_yet_still_counts_as_booked(self):
        data = {"events": _listed(self.events)}
        self.assertEqual(self._apply(data), [self.first])
        self.assertFalse(self.p.store.get("happy_hour_confirmed_codes"))
        self.assertEqual(self._apply(data), [self.first])          # the cached reply

    def test_listed_is_remembered_and_saved(self):
        self._apply({"events": _listed(self.events, 0)})
        self.assertEqual(self.p.store["happy_hour_confirmed_codes"], [self.first])
        self.p._save_accumulators.assert_called()

    def test_a_moved_slot_is_dropped(self):
        self._apply({"events": _listed(self.events, 0)})
        data = {"events": _listed(self.events, 2)}
        self.assertEqual(self._apply(data), [self.events[2]["code"]])
        self.assertEqual(self._apply(data), [self.events[2]["code"]])

    def test_a_cancelled_slot_is_dropped(self):
        self._apply({"events": _listed(self.events, 0)})
        self.assertEqual(self._apply({"events": _listed(self.events)}), [])

    def test_a_dropped_slot_stays_dropped(self):
        self._apply({"events": _listed(self.events, 0)})
        self._apply({"events": _listed(self.events)})
        later = {"events": _listed(self.events)}
        later["events"][0]["start_at"] = datetime.now(timezone.utc) - timedelta(minutes=10)
        self.assertEqual(self._apply(later, history=()), [])

    def test_a_dropped_slot_on_a_cached_reply_loses_the_old_override(self):
        data = {"events": _listed(self.events)}
        self._apply(data)                                          # forced
        self.p.store["happy_hour_confirmed_codes"] = [self.first]  # confirmed since
        self.assertEqual(self._apply(data), [])

    def test_a_listed_slot_put_back_counts_again(self):
        self.p.store["happy_hour_confirmed_codes"] = [self.first]
        self.assertEqual(self._apply({"events": _listed(self.events, 0)}), [self.first])

    def test_an_empty_reply_takes_nothing_back(self):
        self._apply({"events": _listed(self.events, 0)})
        self.assertEqual(self._apply({"events": _listed(self.events)}, history=()),
                         [self.first])

    def test_an_hour_under_way_is_never_taken_back(self):
        self.p.store["happy_hour_confirmed_codes"] = [self.first]
        data = {"events": _listed(self.events)}
        data["events"][0]["start_at"] = datetime.now(timezone.utc) - timedelta(minutes=10)
        self.assertEqual(self._apply(data), [self.first])

    def test_moved_before_octopus_ever_listed_it(self):
        self.assertEqual(self._apply({"events": _listed(self.events, 2)}),
                         [self.events[2]["code"]])
        self.assertEqual(self.p.store["happy_hour_dropped_codes"], [self.first])

    def test_two_of_the_plugins_own_slots_listed_one_at_a_time(self):
        second = self.events[1]["code"]
        self.p.store["happy_hour_booked_codes"] = [self.first, second]
        self.assertEqual(self._apply({"events": _listed(self.events, 0)}),
                         [self.first, second])

    def test_nothing_more_is_booked_on_a_day_the_owner_changed(self):
        data = {"token_balance": 7, "events": _slot_events()}
        ordinary = _mk(pv_kwh=8.0)
        ordinary._auto_book_happy_hours(dict(data, events=_slot_events()), THURSDAY)
        self.assertTrue(ordinary.octopus.book_happy_hour_event.called)     # control
        changed = _mk(pv_kwh=8.0)
        changed.store["happy_hour_dropped_codes"] = ["EVENT_11"]            # moved or cancelled
        changed._auto_book_happy_hours(data, THURSDAY)
        changed.octopus.book_happy_hour_event.assert_not_called()

    def test_the_confirmed_slots_survive_a_restart(self):
        import inspect
        save = inspect.getsource(plugin.Plugin._save_accumulators_locked)
        self.assertIn('"happy_hour_confirmed_codes":', save)
        src = inspect.getsource(sys.modules["plugin_accounting"])
        self.assertIn('"happy_hour_booked_codes", "happy_hour_confirmed_codes",', src)
        self.assertIn('"happy_hour_dropped_codes":', save)


if __name__ == "__main__":
    unittest.main()
