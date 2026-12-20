"""5.152.5 - a failed first Octopus read is retried in minutes, and is not a tariff.

On 20-Dec-2026 the server was forced to reboot at 11:24. The plugin's first Octopus
read, at 11:25:36, ran before the network was up and failed. It returned "Unknown",
the planner took that for a tariff it did not recognise, held the grid import and
sent "Battery import held tonight" at 11:27, and the next read was 30 minutes away.
Now a failed read with nothing good held is marked fetch_failed, the manager waits
for it as it waits for a first read, and the refresh retries after 1 minute,
doubling to the usual 30. Only the refresh writes the retry time (review 20-12-2026:
a clear in the tick could land after the worker had set the next try).
"""
import os
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                "..", "..", "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin")))
import test_review_2026_12_06_tick as T    # noqa: E402  (its real-plugin tick harness)
import octopus_api                           # noqa: E402
import plugin                                # noqa: E402

NOW = T.NOW
FAILED = {"tariff_key": octopus_api.TARIFF_UNKNOWN, "tariff_code": "", "product_code": "",
          "display_name": "Unknown", "fetch_failed": True}
FLUX = {"tariff_key": octopus_api.TARIFF_FLUX, "tariff_code": "E-1R-FLUX-IMPORT-23-02-14-F",
        "product_code": "FLUX-IMPORT-23-02-14", "display_name": "Octopus Flux"}


def _offline_api():
    api = octopus_api.OctopusAPI(api_key="k", account_id="A", mpan="m", serial="s",
                                 logger=MagicMock())
    api._detect_tariff_from_account = MagicMock(return_value=None)
    api._detect_tariff_from_kraken = MagicMock(return_value=None)
    return api


class TestAFailedReadSaysSo(unittest.TestCase):

    def test_nothing_held_and_no_answer_is_marked_failed(self):
        info = _offline_api().get_current_tariff()
        self.assertEqual(info["tariff_key"], octopus_api.TARIFF_UNKNOWN)
        self.assertTrue(info.get("fetch_failed"))

    def test_the_debounce_answer_is_marked_failed_too(self):
        api = _offline_api()
        api.get_current_tariff()
        self.assertTrue(api.get_current_tariff().get("fetch_failed"))   # inside the 2 min

    def test_a_good_tariff_held_from_before_is_served_unmarked(self):
        api = _offline_api()
        api._tariff_cache, api._tariff_cache_at = dict(FLUX), 0.0
        info = api.get_current_tariff()
        self.assertEqual(info["tariff_key"], octopus_api.TARIFF_FLUX)
        self.assertNotIn("fetch_failed", info)



class TestRetrySchedule(T._RealPlugin):

    def delays(self, n):
        out = []
        for _ in range(n):
            with patch.object(plugin.time, "time", return_value=1000.0):
                self.p._schedule_octopus_retry(True)
            out.append(self.p.store["octopus_retry_at"] - 1000.0)
        return out

    def test_one_minute_doubling_to_thirty(self):
        self.assertEqual(self.delays(8), [60, 120, 240, 480, 960, 1800, 1800, 1800])

    def test_two_tries_fall_inside_the_managers_wait(self):
        d = self.delays(2)
        self.assertLess(d[0] + d[1], plugin.TARIFF_WAIT_S)

    def test_a_good_read_clears_it_and_starts_again_at_one_minute(self):
        self.delays(3)
        self.p._schedule_octopus_retry(False)
        self.assertIsNone(self.p.store["octopus_retry_at"])
        self.assertEqual(self.delays(1), [60])


class TestTheRefreshSchedulesIt(T._RealPlugin):

    def test_a_failed_refresh_sets_the_retry(self):
        p = self.p
        p.octopus = MagicMock()
        p.octopus.get_current_tariff.return_value = dict(FAILED)
        p.octopus.get_all_monitored_rates.return_value = {}
        p.pluginPrefs = {"solarOverflowShadowEnabled": False}
        p._refresh_octopus_rates()
        self.assertIsNotNone(p.store.get("octopus_retry_at"))
        p.octopus.get_current_tariff.assert_called_with(force=False, skip_failure_wait=False)

    def test_a_retry_skips_the_clients_failure_wait(self):
        p = self.p
        p.store["octopus_retry_n"] = 1
        p.octopus = MagicMock()
        p.octopus.get_current_tariff.return_value = dict(FLUX)
        p.octopus.get_all_monitored_rates.return_value = {}
        p.pluginPrefs = {"solarOverflowShadowEnabled": False}
        p._refresh_octopus_rates()
        p.octopus.get_current_tariff.assert_called_with(force=False, skip_failure_wait=True)
        self.assertIsNone(p.store["octopus_retry_at"])

    def test_a_failed_read_keeps_the_good_tariff_already_held(self):
        p = self.p
        p.latest_rates_data = {"tariff_info": dict(FLUX)}
        p.octopus = MagicMock()
        p.octopus.get_current_tariff.return_value = dict(FAILED)
        p.octopus.get_all_monitored_rates.return_value = {}
        p.pluginPrefs = {"solarOverflowShadowEnabled": False}
        p._refresh_octopus_rates()
        self.assertEqual(p.latest_rates_data["tariff_info"]["tariff_key"], octopus_api.TARIFF_FLUX)
        self.assertIsNotNone(p.store["octopus_retry_at"])      # still retried

    def test_a_raise_after_the_tariff_read_schedules_once(self):
        p = self.p
        p.octopus = MagicMock()
        p.octopus.get_current_tariff.return_value = dict(FAILED)
        p.octopus.get_all_monitored_rates.side_effect = RuntimeError("boom")
        p._refresh_octopus_rates()
        self.assertEqual(p.store["octopus_retry_n"], 1)

    def test_a_read_that_raises_pushes_the_retry_on(self):
        p = self.p
        p.store["octopus_retry_at"] = 1.0                   # due long ago
        p.octopus = MagicMock()
        p.octopus.get_current_tariff.side_effect = RuntimeError("boom")
        p._refresh_octopus_rates()
        self.assertGreater(p.store["octopus_retry_at"], time.time())

    def test_the_client_skips_its_failure_wait_only_when_asked(self):
        api = _offline_api()
        api.get_current_tariff()
        api.get_current_tariff()
        self.assertEqual(api._detect_tariff_from_account.call_count, 1)   # inside the wait
        api.get_current_tariff(skip_failure_wait=True)
        self.assertEqual(api._detect_tariff_from_account.call_count, 2)


class TestTheTickRetries(T._TickBase):

    def test_a_due_retry_starts_a_refresh_inside_the_30_minutes(self):
        p = self.p
        p.store["last_octopus"] = NOW - 200
        p.store["octopus_retry_at"] = NOW - 1
        p._tick(NOW)
        p._start_octopus_refresh.assert_called_once()
        self.assertEqual(p.store["last_octopus"], NOW)

    def test_a_worker_that_finishes_at_once_keeps_its_retry(self):
        # The fault the review found: the worker failed from the client's cache,
        # set the next try, and the tick then cleared it. Run the worker inline.
        p = self.p
        p.store["last_octopus"] = NOW - 200
        p.store["octopus_retry_at"] = NOW - 1

        def inline():
            p._schedule_octopus_retry(True)
            return True
        p._start_octopus_refresh.side_effect = inline
        p._tick(NOW)
        self.assertIsNotNone(p.store["octopus_retry_at"])

    def test_a_retry_not_yet_due_waits(self):
        p = self.p
        p.store["last_octopus"] = NOW - 200
        p.store["octopus_retry_at"] = NOW + 60
        p._tick(NOW)
        p._start_octopus_refresh.assert_not_called()

    def test_no_retry_keeps_the_usual_30_minutes(self):
        p = self.p
        p.store["last_octopus"] = NOW - 200
        p._tick(NOW)
        p._start_octopus_refresh.assert_not_called()


class TestTheManagerWaitsForIt(T._RealPlugin):

    def test_a_failed_read_is_waited_for_like_no_read(self):
        self.p.latest_rates_data = {"tariff_info": dict(FAILED)}
        self.assertTrue(self.p._tariff_pending())

    def test_a_failed_read_still_ends_the_wait_after_five_minutes(self):
        self.p.latest_rates_data = {"tariff_info": dict(FAILED)}
        self.p.store["tariff_wait_since"] = time.time() - plugin.TARIFF_WAIT_S - 1
        self.assertFalse(self.p._tariff_pending())

    def test_a_real_tariff_ends_the_wait(self):
        self.p.latest_rates_data = {"tariff_info": dict(FLUX)}
        self.assertFalse(self.p._tariff_pending())

    def test_a_failed_read_is_not_a_tariff_that_was_read(self):
        self.p.latest_rates_data = {"tariff_info": dict(FAILED)}
        self.assertFalse(self.p._build_tariff_data().tariff_fetched)
        self.p.latest_rates_data = {"tariff_info": dict(FLUX)}
        self.assertTrue(self.p._build_tariff_data().tariff_fetched)


if __name__ == "__main__":
    unittest.main()
