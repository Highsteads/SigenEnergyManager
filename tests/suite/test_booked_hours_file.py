"""booked_free_hours.json: the booked Happy Hours the report scripts read (5.152.1)."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from test_happy_hour_plugin import LONDON, _mk, _slot_events, plugin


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

    def test_a_slot_moved_in_the_app_replaces_the_one_the_plugin_booked(self):
        events = _events()
        events[2]["joined"] = True                      # what Octopus lists now
        out = _poll(events, codes=[events[0]["code"]])  # what the plugin booked
        self.assertEqual([s["code"] for s in out["slots"]], [events[2]["code"]])
        again = _poll(events, codes=[events[0]["code"]])   # the cached reply again
        self.assertEqual([s["code"] for s in again["slots"]], [events[2]["code"]])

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


if __name__ == "__main__":
    unittest.main()
