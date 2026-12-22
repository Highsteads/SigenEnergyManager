#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_flux_strategy.py
# Description: Contract tests for the Flux planner, including every scenario
#              raised in the Codex review: event commitments, chronological
#              budgets, the two floors, strict validation, DST and headroom.
# Author:      CliveS & Claude Opus 5 (1M context)
# Date:        16-09-2026
# Version:     2.0

import math
import unittest
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import flux_strategy as fs

LONDON = ZoneInfo("Europe/London")

# A published Flux day in the API's real shape: a handful of spans, not 48 rows.
IMPORT_P = {"cheap": 16.8, "day": 31.4, "peak": 44.9}
EXPORT_P = {"cheap": 4.7,  "day": 10.2, "peak": 29.6}
BANDS_SPEC = ((0, 2, "day"), (2, 5, "cheap"), (5, 16, "day"),
              (16, 19, "peak"), (19, 24, "day"))


def _spans(day, prices, days=3):
    """Contiguous spans from `day`, covering `days` local days.

    Boundaries are built from LOCAL WALL TIMES, not by adding hours to local
    midnight — Flux bands are fixed in local time, so on the spring-forward day
    the 02:00-05:00 cheap band is 01:00-04:00 UTC and the band before it is one
    real hour long. Adding UTC hours to midnight produces spans an hour out on
    both changeover days, which is the fixture making the same mistake as the
    code it is meant to catch.
    """
    out = []
    for offset in range(days):
        d = day + timedelta(days=offset)
        for h0, h1, key in BANDS_SPEC:
            start = fs._wall(LONDON, d, fs.time(h0, 0))
            end   = (fs._wall(LONDON, d + timedelta(days=1), fs.time(0, 0))
                     if h1 == 24 else fs._wall(LONDON, d, fs.time(h1, 0)))
            out.append(fs.RateSpan(start=start, end=end, p=prices[key]))
    return out


def _bands(day=None, now=None, imp=None, exp=None):
    day = day or datetime(2026, 9, 16, tzinfo=LONDON).date()
    now = now or fs._wall(LONDON, day, fs.time(0, 0))
    return fs.derive_bands(_spans(day, imp or IMPORT_P),
                           _spans(day, exp or EXPORT_P), LONDON, now, day)


def _profile(daily_kwh=24.0):
    return fs.HalfHourProfile([daily_kwh / 48.0] * 48, LONDON)


def _pv(day, total_kwh, first_hour=8, last_hour=17, days=3):
    buckets = {}
    hours = last_hour - first_hour
    for offset in range(days):
        d = day + timedelta(days=offset)
        for h in range(24):
            wh = (total_kwh * 1000.0 / hours) if first_hour <= h < last_hour else 0.0
            buckets[f"{d:%Y-%m-%d} {h:02d}:00:00"] = wh
    return fs.HourlyPvForecast(buckets, LONDON)


def _site(**over):
    base = dict(
        capacity_kwh=35.04, charge_power_w=10000, discharge_power_w=10000,
        export_limit_w=4000, import_limit_w=10000, import_limit_verified=True,
        efficiency=0.94, wear_p_per_kwh=5.0, reserve_pct=20.0,
    )
    base.update(over)
    return fs.FluxSite(**base)


def _flows(pv_w=0.0, house_w=500.0, grid_w=500.0):
    return fs.FluxFlows(pv_w=pv_w, house_w=house_w, grid_w=grid_w)


def _inputs(local_hhmm, soc_pct=50.0, day=(2026, 9, 16), **over):
    d   = datetime(*day, tzinfo=LONDON).date()
    now = fs._wall(LONDON, d, fs.time(local_hhmm[0], local_hhmm[1]))
    kw = dict(
        now=now, local_tz=LONDON, bands=_bands(d, now), site=_site(),
        soc_pct=soc_pct, house=_profile(), pv=_pv(d, 20.0), flows=_flows(),
        commitments=(),
        tariff_verified=True, commissioned=True, enabled=True,
        rates_age_s=600.0, forecast_age_s=600.0, telemetry_age_s=2.0,
        flows_age_s=2.0, profile_age_s=3600.0,
    )
    kw.update(over)
    return fs.FluxInputs(**kw)


def _axle(day, start_h, end_h, kw=4.0, announced_h=None):
    d = datetime(*day, tzinfo=LONDON).date() if isinstance(day, tuple) else day
    start = fs._wall(LONDON, d, fs.time(start_h, 0))
    end   = fs._wall(LONDON, d, fs.time(end_h, 0))
    hours = (end - start).total_seconds() / 3600.0
    return fs.EventCommitment(
        source="axle", kind="export", start=start, end=end,
        energy_kwh=kw * hours, event_id=f"axle-{start_h}",
        announced_at=(fs._wall(LONDON, d, fs.time(announced_h, 0))
                      if announced_h is not None else None))


# ================================================================
# 1. Event commitments
# ================================================================

class TestEventCommitments(unittest.TestCase):
    """An owner flag says 'not now'. A commitment says how many kWh, and when."""

    def test_an_18_to_19_axle_window_is_reserved_out_of_the_peak_export(self):
        """The classic overlap: the Axle window sits inside the Flux peak."""
        free = fs.plan(_inputs((16, 30), soc_pct=95.0))
        held = fs.plan(_inputs((16, 30), soc_pct=95.0,
                               commitments=(_axle((2026, 9, 16), 18, 19),)))
        self.assertEqual(free.mode, fs.MODE_EXPORT)
        self.assertGreater(held.discharge_cutoff_pct, free.discharge_cutoff_pct)
        self.assertLess(held.planned_kwh, free.planned_kwh)
        self.assertAlmostEqual(held.committed_kwh, 4.0, places=3)

    def test_a_19_to_20_axle_window_is_reserved_even_though_it_is_outside_the_peak(self):
        """After the peak ends is exactly when a naive planner would sell it."""
        free = fs.plan(_inputs((16, 30), soc_pct=95.0))
        held = fs.plan(_inputs((16, 30), soc_pct=95.0,
                               commitments=(_axle((2026, 9, 16), 19, 20),)))
        self.assertGreater(held.discharge_cutoff_pct, free.discharge_cutoff_pct)
        self.assertAlmostEqual(held.committed_kwh, 4.0, places=3)

    def test_axle_and_octopus_on_the_same_day_are_both_reserved(self):
        axle = _axle((2026, 9, 16), 18, 19)
        octo = fs.EventCommitment(
            source="octopus", kind="export",
            start=fs._wall(LONDON, datetime(2026, 9, 16).date(), fs.time(20, 0)),
            end=fs._wall(LONDON, datetime(2026, 9, 16).date(), fs.time(21, 0)),
            energy_kwh=4.0, event_id="ss-1")
        one  = fs.plan(_inputs((16, 30), soc_pct=95.0, commitments=(axle,)))
        both = fs.plan(_inputs((16, 30), soc_pct=95.0, commitments=(axle, octo)))
        self.assertAlmostEqual(both.committed_kwh, 8.0, places=3)
        self.assertGreater(both.discharge_cutoff_pct, one.discharge_cutoff_pct)

    def test_a_late_announcement_changes_the_plan_immediately(self):
        """Same clock, same battery — only the announcement is new."""
        before = fs.plan(_inputs((16, 30), soc_pct=95.0))
        after  = fs.plan(_inputs((16, 30), soc_pct=95.0,
                                 commitments=(_axle((2026, 9, 16), 17, 18,
                                                    announced_h=16),)))
        self.assertNotEqual(before.control_key(), after.control_key())
        self.assertGreater(after.discharge_cutoff_pct, before.discharge_cutoff_pct)

    def test_a_cancelled_event_releases_the_energy_again(self):
        """Cancellation is the commitment leaving the set, and it must be free."""
        held = fs.plan(_inputs((16, 30), soc_pct=95.0,
                               commitments=(_axle((2026, 9, 16), 18, 19),)))
        gone = fs.plan(_inputs((16, 30), soc_pct=95.0, commitments=()))
        self.assertLess(gone.discharge_cutoff_pct, held.discharge_cutoff_pct)
        self.assertGreater(gone.planned_kwh, held.planned_kwh)

    def test_the_commitment_signature_notices_a_new_or_changed_event(self):
        a = _axle((2026, 9, 16), 18, 19)
        b = _axle((2026, 9, 16), 18, 19, kw=6.0)
        self.assertEqual(fs.commitment_signature((a,)), fs.commitment_signature((a,)))
        self.assertNotEqual(fs.commitment_signature((a,)), fs.commitment_signature((b,)))
        self.assertNotEqual(fs.commitment_signature((a,)), fs.commitment_signature(()))

    def test_a_commitment_bigger_than_the_battery_is_reported_not_invented(self):
        """Promised energy the battery cannot hold is a fact, not a rounding."""
        huge = fs.EventCommitment(
            source="axle", kind="export",
            start=fs._wall(LONDON, datetime(2026, 9, 16).date(), fs.time(6, 0)),
            end=fs._wall(LONDON, datetime(2026, 9, 16).date(), fs.time(23, 0)),
            energy_kwh=120.0, event_id="huge")
        d = fs.plan(_inputs((2, 30), soc_pct=30.0, commitments=(huge,)))
        self.assertGreater(d.infeasible_kwh, 0.0)
        self.assertIn("not fit", d.reason)

    def test_the_charge_window_buys_for_a_commitment_it_cannot_yet_serve(self):
        plain     = fs.plan(_inputs((2, 30), soc_pct=30.0))
        committed = fs.plan(_inputs((2, 30), soc_pct=30.0,
                                    commitments=(_axle((2026, 9, 16), 18, 19),)))
        self.assertEqual(committed.mode, fs.MODE_CHARGE)
        self.assertGreater(committed.planned_kwh, plain.planned_kwh)

    def test_an_event_reward_is_never_added_to_the_tariff_price(self):
        """Different money for the same kWh. The margin must not move."""
        paid = _axle((2026, 9, 16), 18, 19)
        paid = fs.EventCommitment(**{**paid.__dict__, "reward_p_per_kwh": 300.0})
        a = fs.plan(_inputs((16, 30), soc_pct=95.0))
        b = fs.plan(_inputs((16, 30), soc_pct=95.0, commitments=(paid,)))
        self.assertEqual(a.margin_p, b.margin_p)

    def test_household_demand_is_not_counted_twice_against_a_commitment(self):
        """The reservation is the EVENT's energy, not the event plus the house.

        With a flat 24 kWh day, an hour of house load is 1 kWh; a 4 kWh event in
        that hour must raise the floor by the event's own energy and its losses,
        not by 5 kWh.
        """
        site = _site()
        base = fs.plan(_inputs((16, 30), soc_pct=95.0))
        ev   = fs.plan(_inputs((16, 30), soc_pct=95.0,
                               commitments=(_axle((2026, 9, 16), 18, 19),)))
        rise_kwh = ((ev.discharge_cutoff_pct - base.discharge_cutoff_pct) / 100.0
                    * site.capacity_kwh)
        self.assertGreater(rise_kwh, 4.0 - 0.6)
        self.assertLess(rise_kwh, 4.0 / site.one_way_efficiency + 0.8)


# ================================================================
# 2. Chronological energy budget
# ================================================================

class TestChronologicalBudget(unittest.TestCase):

    def test_an_afternoon_of_sun_cannot_supply_a_dawn_load(self):
        """The whole point of the rewrite: a day total would net these to zero.

        Load lands 05:00-08:00, the sun arrives from noon. A day-total planner
        sees 12 kWh of load and 12 kWh of sun and buys nothing.
        """
        d   = datetime(2026, 9, 16, tzinfo=LONDON).date()
        now = fs._wall(LONDON, d, fs.time(2, 30))
        slots = [0.0] * 48
        for i in range(10, 16):          # 05:00-08:00 local
            slots[i] = 2.0
        house = fs.HalfHourProfile(slots, LONDON)
        buckets = {}
        for offset in range(3):
            dd = d + timedelta(days=offset)
            for h in range(24):
                buckets[f"{dd:%Y-%m-%d} {h:02d}:00:00"] = 4000.0 if 12 <= h < 15 else 0.0
        pv = fs.HourlyPvForecast(buckets, LONDON)
        # Unprofitable peak, so the only kWh bought are the household's — this
        # test is about WHEN energy arrives, not about trading.
        lean = _bands(d, now, exp={**EXPORT_P, "peak": 18.0})
        decision = fs.plan(_inputs((2, 30), soc_pct=20.0, house=house, pv=pv,
                                   bands=lean))
        self.assertEqual(decision.mode, fs.MODE_CHARGE)
        self.assertGreaterEqual(decision.planned_kwh, 10.0)

    def test_the_same_energy_arriving_before_the_load_is_not_bought(self):
        """The mirror case, which is what proves the first one is about ORDER."""
        d = datetime(2026, 9, 16, tzinfo=LONDON).date()
        slots = [0.0] * 48
        for i in range(36, 42):          # 18:00-21:00 local
            slots[i] = 2.0
        house = fs.HalfHourProfile(slots, LONDON)
        buckets = {}
        for offset in range(3):
            dd = d + timedelta(days=offset)
            for h in range(24):
                buckets[f"{dd:%Y-%m-%d} {h:02d}:00:00"] = 4000.0 if 9 <= h < 12 else 0.0
        pv = fs.HourlyPvForecast(buckets, LONDON)
        lean = _bands(d, fs._wall(LONDON, d, fs.time(2, 30)),
                      exp={**EXPORT_P, "peak": 18.0})
        # v2.16: nor the margin on top of the sized charge, for the same reason.
        margin = mock.patch.object(fs, "CHARGE_MARGIN_KWH", 0.0)
        margin.start()
        self.addCleanup(margin.stop)
        # v2.9: this test is about how the HOUSEHOLD charge is sized, so the nightly
        # minimum (which would add 10 kWh from 20%) is switched off for it.
        saved, fs.CHARGE_MIN_PCT = fs.CHARGE_MIN_PCT, 0.0
        try:
            decision = fs.plan(_inputs((2, 30), soc_pct=20.0, house=house, pv=pv,
                                       bands=lean))
        finally:
            fs.CHARGE_MIN_PCT = saved
        self.assertLess(decision.planned_kwh, 6.0)

    def test_daytime_load_served_directly_by_pv_is_not_battery_headroom(self):
        """Gross solar is not the headroom requirement.

        A house that eats most of its own generation leaves little to bank, so
        the charge must not be cut back as though all of it were arriving.
        """
        d = datetime(2026, 9, 16, tzinfo=LONDON).date()
        hungry = fs.HalfHourProfile(
            [2.0 if 16 <= i < 34 else 0.2 for i in range(48)], LONDON)  # 08:00-17:00
        sunny  = _pv(d, 20.0)
        lean   = _bands(d, fs._wall(LONDON, d, fs.time(2, 30)),
                        exp={**EXPORT_P, "peak": 18.0})
        greedy = fs.plan(_inputs((2, 30), soc_pct=30.0, house=hungry, pv=sunny,
                                 bands=lean))
        idle   = fs.plan(_inputs((2, 30), soc_pct=30.0, house=_profile(8.0),
                                 pv=sunny, bands=lean))
        self.assertGreater(greedy.planned_kwh, idle.planned_kwh)

    def test_the_cheap_window_house_load_is_added_to_the_charge(self):
        """A charge the house eats half of does not arrive at 05:00 intact."""
        d     = datetime(2026, 9, 16, tzinfo=LONDON).date()
        lean  = _bands(d, fs._wall(LONDON, d, fs.time(2, 15)),
                       exp={**EXPORT_P, "peak": 18.0})
        quiet = fs.plan(_inputs((2, 15), soc_pct=30.0, house=_profile(6.0), bands=lean))
        busy  = fs.plan(_inputs((2, 15), soc_pct=30.0, house=_profile(48.0), bands=lean))
        self.assertGreater(busy.planned_kwh, quiet.planned_kwh)

    def test_charging_respects_the_maximum_charge_soc_even_for_arbitrage(self):
        d = fs.plan(_inputs((2, 30), soc_pct=20.0,
                            site=_site(max_charge_soc_pct=85.0)))
        self.assertLessEqual(d.charge_cutoff_pct, 85.0)

    def test_solar_headroom_never_pushes_the_target_below_the_reserve(self):
        d = fs.plan(_inputs((2, 30), soc_pct=5.0,
                            pv=_pv(datetime(2026, 9, 16, tzinfo=LONDON).date(), 40.0)))
        self.assertEqual(d.mode, fs.MODE_CHARGE)
        self.assertGreaterEqual(d.charge_cutoff_pct, 19.0)

    def test_a_sunnier_day_still_buys_less(self):
        day   = datetime(2026, 9, 16, tzinfo=LONDON).date()
        lean  = _bands(day, fs._wall(LONDON, day, fs.time(2, 30)),
                       exp={**EXPORT_P, "peak": 18.0})
        dull  = fs.plan(_inputs((2, 30), soc_pct=25.0, pv=_pv(day, 2.0), bands=lean))
        sunny = fs.plan(_inputs((2, 30), soc_pct=25.0, pv=_pv(day, 30.0), bands=lean))
        self.assertLess(sunny.planned_kwh, dull.planned_kwh)

    def test_efficiency_is_two_one_way_legs_whose_product_is_the_round_trip(self):
        site = _site(efficiency=0.94)
        self.assertAlmostEqual(site.one_way_efficiency ** 2, 0.94, places=9)

    def test_the_simulation_charges_losses_in_both_directions(self):
        """1 kWh of surplus PV banks less than 1 kWh; 1 kWh of load costs more."""
        inputs = _inputs((12, 0), soc_pct=50.0)
        start  = 10.0
        end, _low, _unmet, _high = fs.simulate(
            inputs, start,
            fs._wall(LONDON, datetime(2026, 9, 16).date(), fs.time(12, 0)),
            fs._wall(LONDON, datetime(2026, 9, 16).date(), fs.time(13, 0)))
        self.assertNotEqual(end, start)


class TestResaleBuyingLeavesRoomForABrighterDay(unittest.TestCase):
    """v2.2 (5.113.0). Live 21 and 23 Sep-2026: the 02:00 charge bought 15.4 and
    15.9 kWh to sell at the peak on forecasts of 15.6 and 17.8 kWh. The days
    brought 31.5 and 23.4, the battery was full by late morning, and 13.0 and
    7.4 kWh went out before 4pm at the day export rate. The 4pm-7pm sale was the
    same 11.8 kWh as on days that bought nothing."""

    DAY = datetime(2026, 9, 21, tzinfo=LONDON).date()

    def _bell(self, total_kwh):
        """A day of sun from 7am to 7pm, peaking at 1pm, like an equinox day."""
        w = [math.sin(math.pi * (h + 0.5 - 7) / 12) if 7 <= h < 19 else 0.0
             for h in range(24)]
        return fs.HourlyPvForecast(
            {f"{self.DAY + timedelta(days=o):%Y-%m-%d} {h:02d}:00:00":
             total_kwh * 1000.0 * w[h] / sum(w) for o in range(3) for h in range(24)},
            LONDON)

    def _displaced(self, pv, start_kwh, house):
        sim = fs.SimInputs(site=_site(), house=house, pv=pv)
        r = fs.walk(sim.site, fs.build_steps(sim, fs._wall(LONDON, self.DAY, fs.time(5, 0)),
                                             fs._wall(LONDON, self.DAY, fs.time(16, 0))),
                    start_kwh)
        return r.spill_kwh - r.free_in_kwh

    def _target_kwh(self, decision):
        if decision.mode != fs.MODE_CHARGE:
            return None
        return decision.charge_cutoff_pct / 100.0 * _site().capacity_kwh

    def test_a_brighter_day_than_forecast_would_not_push_the_purchase_out(self):
        """A busy 30 kWh house on a 31 kWh forecast: the house eats enough of the
        sun that plenty is left to sell at 4pm on the forecast itself, but a day
        a third brighter would fill the battery by early afternoon. Without the
        check this bought 6.5 kWh; with it, 3.6."""
        pv    = self._bell(31.0)
        busy  = _profile(30.0)
        now   = fs._wall(LONDON, self.DAY, fs.time(2, 0))
        lean  = _bands(self.DAY, now, exp={**EXPORT_P, "peak": 18.0})
        trade = fs.plan(_inputs((2, 0), soc_pct=30.0, day=(2026, 9, 21), pv=pv, house=busy))
        house = fs.plan(_inputs((2, 0), soc_pct=30.0, day=(2026, 9, 21), pv=pv, house=busy,
                                bands=lean))
        self.assertIn("is for the peak window", trade.reason)
        top  = self._target_kwh(trade)
        base = self._target_kwh(house) or 30.0 / 100.0 * _site().capacity_kwh
        # v2.7: the charge plans on CHARGE_PV_FACTOR of the forecast, and the
        # brighter-day check is made on that planning forecast.
        bright = pv.scaled(fs.CHARGE_PV_FACTOR * fs.RESALE_PV_OPTIMISM)
        pushed_out = (self._displaced(bright, top, busy)
                      - self._displaced(bright, base, busy))
        # a whole percent of rounding on the target, on top of the tolerance
        self.assertLessEqual(pushed_out, fs.RESALE_SPILL_TOLERANCE + 0.4)

    def test_the_night_of_21_september(self):
        """The live case: 56.7% at 2am, 15.6 kWh forecast, a 21.5 kWh house. The
        old planner bought 11.6 kWh to sell (logged at 02:00:02); the sun alone
        left enough at 4pm to fill most of the three-hour sale."""
        d = fs.plan(_inputs((2, 0), soc_pct=56.7, day=(2026, 9, 21),
                            pv=self._bell(15.6), house=_profile(21.5)))
        bought = d.planned_kwh if d.mode == fs.MODE_CHARGE else 0.0
        # v2.2 bought under 5 kWh here. v2.7 plans on 80% of the forecast, which
        # CliveS chose knowing a bright surprise like this one costs a little, so
        # it buys more — but still well short of the old 11.6. v2.16 adds up to
        # CHARGE_MARGIN_KWH, which the forecast has room for here.
        self.assertLess(bought, 8.0 + fs.CHARGE_MARGIN_KWH)
        self.assertLess(bought, 11.6)

    def test_the_peak_only_buys_what_the_sun_does_not_already_leave_there(self):
        """With the brighter-day check out of the way, the purchase is still no
        more than the 4pm-7pm window can sell beyond what the sun leaves."""
        class NoScale(fs.HourlyPvForecast):
            scaled = None
        pv = NoScale({f"{self.DAY + timedelta(days=o):%Y-%m-%d} {h:02d}:00:00":
                      (18000.0 / 9 if 8 <= h < 17 else 0.0)
                      for o in range(3) for h in range(24)}, LONDON)
        inp  = _inputs((2, 0), soc_pct=40.0, day=(2026, 9, 21), pv=pv)
        site = inp.site
        a    = fs._wall(LONDON, self.DAY, fs.time(5, 0))
        peak = fs._wall(LONDON, self.DAY, fs.time(16, 0))
        room = fs._resale_room_kwh(inp, 20.0, a, fs._wall(LONDON, self.DAY + timedelta(days=1),
                                                           fs.time(2, 0)), site.capacity_kwh)
        at_peak, *_ = fs.simulate(inp, 20.0, a, peak)
        keep, _ = fs.required_start_kwh(
            inp, peak, fs._wall(LONDON, self.DAY + timedelta(days=1), fs.time(2, 0)),
            fs._sale_floor_kwh(site), no_charge_until=fs._wall(LONDON, self.DAY, fs.time(19, 0)))
        sellable = 4.0 * 3 / site.one_way_efficiency
        self.assertAlmostEqual(room, max(0.0, sellable - max(0.0, at_peak - keep)), places=6)
        self.assertLess(room, sellable)

    def test_a_dull_day_still_buys_for_the_peak(self):
        d = fs.plan(_inputs((2, 0), soc_pct=30.0, day=(2026, 10, 20),
                            pv=_pv(datetime(2026, 10, 20, tzinfo=LONDON).date(), 3.0)))
        self.assertEqual(d.mode, fs.MODE_CHARGE)
        self.assertIn("is for the peak window", d.reason)

    def test_the_household_charge_is_not_cut_by_the_brighter_day_check(self):
        """Only the resale part is sized on a sunnier day; what the house needs is
        still bought on the forecast itself."""
        pv   = _pv(self.DAY, 15.0)
        now  = fs._wall(LONDON, self.DAY, fs.time(2, 0))
        lean = _bands(self.DAY, now, exp={**EXPORT_P, "peak": 18.0})
        trade = fs.plan(_inputs((2, 0), soc_pct=22.0, day=(2026, 9, 21), pv=pv))
        house = fs.plan(_inputs((2, 0), soc_pct=22.0, day=(2026, 9, 21), pv=pv, bands=lean))
        self.assertEqual(house.mode, fs.MODE_CHARGE)
        self.assertGreaterEqual(trade.charge_cutoff_pct, house.charge_cutoff_pct)

    def test_scaling_a_forecast_scales_every_hour(self):
        pv = _pv(self.DAY, 20.0)
        a, b = fs._wall(LONDON, self.DAY, fs.time(0, 0)), fs._wall(LONDON, self.DAY, fs.time(23, 0))
        self.assertAlmostEqual(pv.scaled(1.35).kwh_between(a, b), 1.35 * pv.kwh_between(a, b))
        with self.assertRaises(ValueError):
            pv.scaled(0)


# ================================================================
# 3. Two floors
# ================================================================

class TestTwoFloors(unittest.TestCase):

    def test_the_house_may_eat_its_own_evening(self):
        """20% reserve plus exactly the evening's demand must be CONSUMABLE.

        A single floor that protected all future household consumption from the
        household itself would leave the battery full and the house importing at
        the day rate — precisely backwards.
        """
        d = fs.plan(_inputs((16, 30), soc_pct=45.0))
        self.assertEqual(d.mode, fs.MODE_SUPPLY_HOUSE)
        self.assertLessEqual(d.household_floor_pct, 21.0)
        self.assertGreater(d.discharge_limit_w, 0)

    def test_but_discretionary_export_may_not_sell_the_evening(self):
        d = fs.plan(_inputs((16, 30), soc_pct=95.0))
        self.assertEqual(d.mode, fs.MODE_EXPORT)
        self.assertGreater(d.protect_soc_pct, d.household_floor_pct)

    def test_the_household_floor_still_protects_a_commitment(self):
        plain = fs.plan(_inputs((16, 30), soc_pct=45.0))
        held  = fs.plan(_inputs((16, 30), soc_pct=45.0,
                                commitments=(_axle((2026, 9, 16), 18, 19),)))
        self.assertGreater(held.household_floor_pct, plain.household_floor_pct)

    def test_the_reserve_is_never_sold_or_consumed_through(self):
        for soc in (21.0, 35.0, 60.0, 100.0):
            for hhmm in ((16, 30), (2, 30), (23, 0)):
                d = fs.plan(_inputs(hhmm, soc_pct=soc))
                self.assertGreaterEqual(d.household_floor_pct, 20.0,
                                        f"reserve breached at {soc}% / {hhmm}")
                if d.owns:
                    self.assertGreaterEqual(d.discharge_cutoff_pct, 20.0)

    def test_the_sale_leaves_a_margin_above_the_reserve_at_2am(self):
        """v2.18: the sale must stop where the night lands above the reserve.

        Stopping exactly at "reserve at 2am" ran 8 of 10 nights to 15-19%
        (3-Nov-2026). The sell floor now carries PEAK_SALE_MARGIN_KWH; the
        house floor does not, so the house may still use that energy.
        """
        d = fs.plan(_inputs((16, 30), soc_pct=95.0))
        saved = fs.PEAK_SALE_MARGIN_KWH
        try:
            fs.PEAK_SALE_MARGIN_KWH = 0.0
            bare = fs.plan(_inputs((16, 30), soc_pct=95.0))
        finally:
            fs.PEAK_SALE_MARGIN_KWH = saved
        self.assertGreaterEqual(saved, 1.0)   # the worst measured night was 1.2 kWh short
        cap = _site().capacity_kwh
        self.assertGreaterEqual(d.protect_soc_pct - bare.protect_soc_pct,
                                100.0 * saved / cap - 1.0)
        self.assertEqual(d.household_floor_pct, bare.household_floor_pct)

    def test_a_raised_policy_floor_outranks_the_flat_reserve(self):
        d = fs.plan(_inputs((16, 30), soc_pct=95.0, site=_site(policy_floor_pct=70.0)))
        self.assertGreaterEqual(d.discharge_cutoff_pct, 70.0)


# ================================================================
# 5. Rate evidence
# ================================================================

class TestRateEvidence(unittest.TestCase):

    def test_bands_are_read_from_one_day_and_never_averaged_across_two(self):
        """An October product change must not produce a price nobody charged."""
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        old = _spans(day, IMPORT_P, days=1)
        new = _spans(day + timedelta(days=1), {"cheap": 21.0, "day": 35.0, "peak": 50.0},
                     days=1)
        now = fs._wall(LONDON, day, fs.time(0, 0))
        bands = fs.derive_bands(old + new, _spans(day, EXPORT_P), LONDON, now, day)
        self.assertIsNotNone(bands)
        self.assertEqual(bands.import_cheap_p, IMPORT_P["cheap"])

    def test_a_gap_in_coverage_is_refused(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        spans = [s for s in _spans(day, IMPORT_P)
                 if not (2 <= s.start.astimezone(LONDON).hour < 5
                         and s.start.astimezone(LONDON).date() == day)]
        now = fs._wall(LONDON, day, fs.time(0, 0))
        self.assertIsNone(fs.derive_bands(spans, _spans(day, EXPORT_P), LONDON, now, day))

    def test_conflicting_overlapping_prices_are_refused(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        spans = _spans(day, IMPORT_P)
        clash = fs.RateSpan(start=spans[1].start, end=spans[1].end, p=99.0)
        now = fs._wall(LONDON, day, fs.time(0, 0))
        self.assertIsNone(fs.derive_bands(spans + [clash], _spans(day, EXPORT_P),
                                          LONDON, now, day))

    def test_the_decision_never_outlives_the_published_prices(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        now = fs._wall(LONDON, day, fs.time(2, 30))
        bands = _bands(day, now)
        short = fs.FluxBands(**{**bands.__dict__,
                                "covers_until": now + timedelta(minutes=8)})
        d = fs.plan(_inputs((2, 30), soc_pct=30.0, bands=short))
        self.assertLessEqual(d.decision_until, now + timedelta(minutes=8))

    def test_prices_that_have_run_out_defer(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        now = fs._wall(LONDON, day, fs.time(2, 30))
        bands = _bands(day, now)
        expired = fs.FluxBands(**{**bands.__dict__, "covers_until": now})
        d = fs.plan(_inputs((2, 30), soc_pct=30.0, bands=expired))
        self.assertTrue(d.deferred)

    def test_a_two_band_go_shape_is_refused(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        base = fs._wall(LONDON, day, fs.time(0, 0))
        go = [fs.RateSpan(base, base + timedelta(hours=5), 8.6),
              fs.RateSpan(base + timedelta(hours=5), base + timedelta(hours=24), 28.0)]
        self.assertIsNone(fs.derive_bands(go, _spans(day, EXPORT_P), LONDON, base, day))

    def test_a_cheap_window_on_a_different_clock_is_refused(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        base = fs._wall(LONDON, day, fs.time(0, 0))
        moved = []
        for offset in range(3):
            b = base + timedelta(days=offset)
            for h0, h1, key in ((0, 1, "day"), (1, 4, "cheap"), (4, 16, "day"),
                                (16, 19, "peak"), (19, 24, "day")):
                moved.append(fs.RateSpan(b + timedelta(hours=h0),
                                         b + timedelta(hours=h1), IMPORT_P[key]))
        self.assertIsNone(fs.derive_bands(moved, _spans(day, EXPORT_P),
                                          LONDON, base, day))


# ================================================================
# 6. Strict validation
# ================================================================

class TestStrictValidation(unittest.TestCase):

    def _deferred(self, **over):
        over.setdefault("soc_pct", 30.0)
        d = fs.plan(_inputs((2, 30), **over))
        self.assertTrue(d.deferred, f"expected a defer, got {d.mode}: {d.reason}")
        self.assertFalse(d.owns)
        return d

    def test_nan_soc_is_refused(self):
        self._deferred(soc_pct=float("nan"))

    def test_infinite_capacity_is_refused(self):
        self._deferred(site=_site(capacity_kwh=float("inf")))

    def test_a_bool_is_not_a_number(self):
        """`isinstance(True, int)` is True, so a bool would read as 1."""
        self._deferred(soc_pct=True)

    def test_a_negative_age_means_a_future_timestamp_and_is_refused(self):
        d = self._deferred(telemetry_age_s=-5.0)
        self.assertIn("future", d.reason)

    def test_an_soc_above_a_hundred_is_refused(self):
        self._deferred(soc_pct=140.0)

    def test_a_negative_soc_is_refused(self):
        self._deferred(soc_pct=-1.0)

    def test_a_reserve_over_a_hundred_is_refused(self):
        self._deferred(site=_site(reserve_pct=180.0))

    def test_a_zero_power_limit_is_refused(self):
        self._deferred(site=_site(charge_power_w=0))

    def test_an_efficiency_over_one_is_refused(self):
        self._deferred(site=_site(efficiency=1.4))

    def test_a_stale_profile_is_refused(self):
        d = self._deferred(profile_age_s=fs.MAX_PROFILE_AGE_S + 1)
        self.assertIn("profile", d.reason)

    def test_a_profile_with_a_negative_slot_is_refused(self):
        with self.assertRaises(ValueError):
            fs.HalfHourProfile([0.5] * 47 + [-1.0], LONDON)

    def test_a_profile_of_the_wrong_length_is_refused(self):
        with self.assertRaises(ValueError):
            fs.HalfHourProfile([0.5] * 47, LONDON)

    def test_an_empty_profile_is_refused_rather_than_read_as_no_need(self):
        with self.assertRaises(ValueError):
            fs.HalfHourProfile([0.0] * 48, LONDON)

    def test_a_nan_in_the_forecast_is_dropped_not_integrated(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        pv = fs.HourlyPvForecast(
            {f"{day:%Y-%m-%d} 12:00:00": float("nan"),
             f"{day:%Y-%m-%d} 13:00:00": 1000.0}, LONDON)
        a = fs._wall(LONDON, day, fs.time(12, 0))
        self.assertFalse(pv.covers(a, a + timedelta(hours=2)))
        self.assertAlmostEqual(pv.kwh_between(a, a + timedelta(hours=2)), 1.0, places=6)

    def test_a_commitment_that_ends_before_it_starts_is_refused(self):
        bad = fs.EventCommitment(
            source="axle", kind="export",
            start=fs._wall(LONDON, datetime(2026, 9, 16).date(), fs.time(19, 0)),
            end=fs._wall(LONDON, datetime(2026, 9, 16).date(), fs.time(18, 0)),
            energy_kwh=4.0)
        self._deferred(commitments=(bad,))

    def test_a_naive_commitment_datetime_is_refused(self):
        bad = fs.EventCommitment(
            source="axle", kind="export",
            start=datetime(2026, 9, 16, 18, 0), end=datetime(2026, 9, 16, 19, 0),
            energy_kwh=4.0)
        self._deferred(commitments=(bad,))

    def test_a_missing_forecast_hour_defers_the_peak_decision_too(self):
        """Zero PV is not the safe reading when it decides whether to hand back.

        In the peak window an unpublished hour read as zero hides the generation
        that decides between exporting and letting the old manager bank it, and a
        charge-blocking mode held over a working roof throws the afternoon away.
        """
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        buckets = {f"{day:%Y-%m-%d} {h:02d}:00:00": 0.0 for h in range(16)}
        d = fs.plan(_inputs((16, 30), soc_pct=95.0,
                            pv=fs.HourlyPvForecast(buckets, LONDON)))
        self.assertTrue(d.deferred)
        self.assertIn("peak window", d.reason)

    def test_a_missing_forecast_hour_defers_the_charge_rather_than_reading_zero(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        buckets = {f"{day:%Y-%m-%d} {h:02d}:00:00": 0.0 for h in range(24)}
        d = self._deferred(pv=fs.HourlyPvForecast(buckets, LONDON))
        self.assertIn("does not cover", d.reason)

    def test_every_missing_input_defers(self):
        for over, fragment in (
                ({"enabled": False},          "switched off"),
                ({"commissioned": False},     "commissioning"),
                ({"tariff_verified": False},  "import and the export"),
                ({"bands": None},             "Flux shape"),
                ({"rates_age_s": fs.MAX_RATES_AGE_S + 1}, "rates"),
                ({"forecast_age_s": fs.MAX_FORECAST_AGE_S + 1}, "forecast"),
                ({"telemetry_age_s": fs.MAX_TELEMETRY_AGE_S + 1}, "inverter reading"),
                ({"soc_pct": None},           "state of charge"),
                ({"house": None},             "consumption profile"),
                ({"pv": None},                "solar forecast"),
                ({"site": _site(import_limit_verified=False)}, "site import limit"),
        ):
            over.setdefault("soc_pct", 30.0)
            d = fs.plan(_inputs((2, 30), **over))
            self.assertTrue(d.deferred, f"{over} did not defer")
            self.assertIn(fragment, d.reason)


# ================================================================
# 7. DST
# ================================================================

# ================================================================
# Per-day solar bias
# ================================================================

class TestPerDayBias(unittest.TestCase):
    """Today and tomorrow carry DIFFERENT corrections, and both are published.

    The day in progress has measured generation behind it and the next one has
    none, so applying today's factor to tomorrow's buckets biases the overnight
    charge by whatever the two disagree by.
    """

    def test_each_day_gets_its_own_factor(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        buckets = {f"{day:%Y-%m-%d} 12:00:00": 1000.0,
                   f"{day + timedelta(days=1):%Y-%m-%d} 12:00:00": 1000.0}
        pv = fs.HourlyPvForecast(buckets, LONDON, bias=1.0,
                                 bias_by_date={day: 1.2,
                                               day + timedelta(days=1): 0.8})
        today_noon = fs._wall(LONDON, day, fs.time(12, 0))
        tmrw_noon  = fs._wall(LONDON, day + timedelta(days=1), fs.time(12, 0))
        self.assertAlmostEqual(
            pv.kwh_between(today_noon, today_noon + timedelta(hours=1)), 1.2, places=6)
        self.assertAlmostEqual(
            pv.kwh_between(tmrw_noon, tmrw_noon + timedelta(hours=1)), 0.8, places=6)

    def test_a_window_spanning_midnight_applies_both(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        buckets = {f"{day:%Y-%m-%d} 23:00:00": 1000.0,
                   f"{day + timedelta(days=1):%Y-%m-%d} 00:00:00": 1000.0}
        pv = fs.HourlyPvForecast(buckets, LONDON,
                                 bias_by_date={day: 2.0,
                                               day + timedelta(days=1): 0.5})
        a = fs._wall(LONDON, day, fs.time(23, 0))
        self.assertAlmostEqual(pv.kwh_between(a, a + timedelta(hours=2)), 2.5, places=6)

    def test_an_unusable_per_day_factor_falls_back_rather_than_breaking(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        buckets = {f"{day:%Y-%m-%d} 12:00:00": 1000.0}
        pv = fs.HourlyPvForecast(buckets, LONDON, bias=1.1,
                                 bias_by_date={day: float("nan")})
        noon = fs._wall(LONDON, day, fs.time(12, 0))
        self.assertAlmostEqual(pv.kwh_between(noon, noon + timedelta(hours=1)),
                               1.1, places=6)

    def test_a_measured_zero_factor_is_kept_not_replaced_by_the_bias(self):
        # 01-11-2026 review: a day with no PV at all gave the Axle cover a factor
        # of 0, which was dropped for the ~1.0 bias, planning the day as full sun.
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        buckets = {f"{day:%Y-%m-%d} 12:00:00": 10000.0}
        pv = fs.HourlyPvForecast(buckets, LONDON, bias=1.0,
                                 bias_by_date={day: 0.0})
        noon = fs._wall(LONDON, day, fs.time(12, 0))
        self.assertAlmostEqual(pv.kwh_between(noon, noon + timedelta(hours=1)),
                               0.0, places=6)

    def test_a_negative_per_day_factor_still_falls_back(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        buckets = {f"{day:%Y-%m-%d} 12:00:00": 1000.0}
        pv = fs.HourlyPvForecast(buckets, LONDON, bias=1.1,
                                 bias_by_date={day: -0.5})
        noon = fs._wall(LONDON, day, fs.time(12, 0))
        self.assertAlmostEqual(pv.kwh_between(noon, noon + timedelta(hours=1)),
                               1.1, places=6)

    def test_a_single_bias_still_applies_when_no_day_is_named(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        buckets = {f"{day:%Y-%m-%d} 12:00:00": 1000.0}
        pv = fs.HourlyPvForecast(buckets, LONDON, bias=1.2)
        noon = fs._wall(LONDON, day, fs.time(12, 0))
        self.assertAlmostEqual(pv.kwh_between(noon, noon + timedelta(hours=1)),
                               1.2, places=6)



class TestDaylightSaving(unittest.TestCase):
    """Real ZoneInfo, both UK changes, through the plugin's own timezone object."""

    SPRING = (2026, 3, 29)     # 01:00 GMT -> 02:00 BST
    AUTUMN = (2026, 10, 25)    # 02:00 BST -> 01:00 GMT

    def test_the_spring_day_is_twenty_three_hours_of_household_load(self):
        p = _profile(24.0)
        d = datetime(*self.SPRING, tzinfo=LONDON).date()
        a = fs._wall(LONDON, d, fs.time(0, 0))
        b = fs._wall(LONDON, d + timedelta(days=1), fs.time(0, 0))
        self.assertAlmostEqual((b - a).total_seconds() / 3600.0, 23.0, places=6)
        # 23 real hours, charged at the local slot rates: one hour is skipped.
        self.assertLess(p.kwh_between(a, b), 24.0)
        self.assertGreater(p.kwh_between(a, b), 22.0)

    def test_the_autumn_day_is_twenty_five_hours_of_household_load(self):
        p = _profile(24.0)
        d = datetime(*self.AUTUMN, tzinfo=LONDON).date()
        a = fs._wall(LONDON, d, fs.time(0, 0))
        b = fs._wall(LONDON, d + timedelta(days=1), fs.time(0, 0))
        self.assertAlmostEqual((b - a).total_seconds() / 3600.0, 25.0, places=6)
        self.assertGreater(p.kwh_between(a, b), 24.0)
        self.assertLess(p.kwh_between(a, b), 26.0)

    def test_the_cheap_window_is_three_real_hours_on_both_changeover_days(self):
        for day in (self.SPRING, self.AUTUMN):
            d = datetime(*day, tzinfo=LONDON).date()
            start = fs._wall(LONDON, d, fs.FLUX_CHEAP_START)
            end   = fs._wall(LONDON, d, fs.FLUX_CHEAP_END)
            self.assertAlmostEqual((end - start).total_seconds() / 3600.0, 3.0,
                                   places=6, msg=f"{day}")

    def test_next_local_never_returns_a_time_in_the_past(self):
        for day in (self.SPRING, self.AUTUMN):
            d = datetime(*day, tzinfo=LONDON).date()
            for hour in range(0, 24):
                now = fs._wall(LONDON, d, fs.time(hour, 0))
                for hhmm in (fs.FLUX_CHEAP_START, fs.FLUX_CHEAP_END,
                             fs.FLUX_PEAK_START, fs.FLUX_PEAK_END):
                    nxt = fs.next_local(now, LONDON, hhmm)
                    self.assertGreater(nxt, now)
                    self.assertLess(nxt - now, timedelta(hours=26))

    def test_the_window_test_agrees_with_the_boundary_walk_on_changeover_days(self):
        for day in (self.SPRING, self.AUTUMN):
            d = datetime(*day, tzinfo=LONDON).date()
            cursor = fs._wall(LONDON, d, fs.time(0, 0))
            stop   = fs._wall(LONDON, d + timedelta(days=1), fs.time(0, 0))
            while cursor < stop:
                inside = fs.in_window(cursor, LONDON, fs.FLUX_CHEAP_START,
                                      fs.FLUX_CHEAP_END)
                local_hour = cursor.astimezone(LONDON).hour
                self.assertEqual(inside, 2 <= local_hour < 5,
                                 f"{day} {cursor.astimezone(LONDON)}")
                cursor += timedelta(minutes=30)

    def test_a_plan_made_on_each_changeover_day_is_coherent(self):
        for day in (self.SPRING, self.AUTUMN):
            d = fs.plan(_inputs((2, 30), soc_pct=30.0, day=day))
            self.assertIn(d.mode, (fs.MODE_CHARGE, fs.MODE_HOLD))
            self.assertLessEqual(d.decision_until - d.decision_at,
                                 timedelta(minutes=fs.MAX_DECISION_MINUTES))

    def test_a_forecast_bucket_is_found_by_local_wall_time_on_a_changeover_day(self):
        d = datetime(*self.AUTUMN, tzinfo=LONDON).date()
        pv = _pv(d, 12.0)
        a  = fs._wall(LONDON, d, fs.time(12, 0))
        self.assertTrue(pv.covers(a, a + timedelta(hours=1)))
        self.assertGreater(pv.kwh_between(a, a + timedelta(hours=1)), 0.0)


# ================================================================
# 8. Physical power caps
# ================================================================

class TestPhysicalHeadroom(unittest.TestCase):

    def test_site_import_headroom_is_the_limit_less_the_house(self):
        inputs = _inputs((2, 30), soc_pct=20.0,
                         flows=_flows(pv_w=0.0, house_w=3000.0, grid_w=3000.0))
        self.assertEqual(fs.import_headroom_w(inputs), 7000)

    def test_the_charge_is_capped_by_that_headroom_not_by_the_inverter_rating(self):
        d = fs.plan(_inputs((2, 30), soc_pct=10.0,
                            flows=_flows(pv_w=0.0, house_w=6000.0, grid_w=6000.0)))
        self.assertEqual(d.mode, fs.MODE_CHARGE)
        self.assertLessEqual(d.charge_limit_w, 4000)

    def test_a_house_already_at_the_site_limit_defers_the_charge(self):
        d = fs.plan(_inputs((2, 30), soc_pct=10.0,
                            flows=_flows(pv_w=0.0, house_w=10000.0, grid_w=10000.0)))
        self.assertTrue(d.deferred)
        self.assertIn("spare import capacity", d.reason)

    def test_pv_already_flowing_counts_against_the_export_cap(self):
        inputs = _inputs((16, 30), soc_pct=95.0,
                         flows=_flows(pv_w=3000.0, house_w=500.0, grid_w=-2500.0))
        self.assertEqual(fs.export_headroom_w(inputs), 4000 - 2500)

    def test_the_export_limit_is_full_power_and_the_inverter_caps_the_meter(self):
        """17-Sep-2026 live: sizing the limit to "cap less live PV" moved every tick
        and read zero when the roof filled the cap, which handed the peak back."""
        for pv in (3000.0, 4700.0, 6000.0):
            with self.subTest(pv=pv):
                d = fs.plan(_inputs((16, 30), soc_pct=95.0,
                                    flows=_flows(pv_w=pv, house_w=500.0, grid_w=-2500.0)))
                self.assertEqual(d.mode, fs.MODE_EXPORT)
                self.assertEqual(d.discharge_limit_w, 10000)
                self.assertEqual(d.charge_limit_w, 0)

    def test_missing_flow_readings_defer_rather_than_assume_the_rating(self):
        d = fs.plan(_inputs((2, 30), soc_pct=20.0, flows=None))
        self.assertTrue(d.deferred)
        self.assertIn("live power readings", d.reason)

    def test_stale_flow_readings_defer(self):
        d = fs.plan(_inputs((2, 30), soc_pct=20.0,
                            flows_age_s=fs.MAX_FLOW_AGE_S + 1))
        self.assertTrue(d.deferred)
        self.assertIn("power readings", d.reason)


# ================================================================
# Windows, leases and the executor contract
# ================================================================

class TestWindowsAndLeases(unittest.TestCase):

    def test_the_charge_is_mode_three_with_no_discharge(self):
        d = fs.plan(_inputs((2, 30), soc_pct=25.0))
        self.assertEqual(d.mode, fs.MODE_CHARGE)
        self.assertEqual(d.ems_mode, fs.EMS_CHARGE_GRID)
        self.assertEqual(d.discharge_limit_w, 0)

    def test_the_export_is_mode_five_with_no_charging(self):
        d = fs.plan(_inputs((16, 30), soc_pct=95.0))
        self.assertEqual(d.ems_mode, fs.EMS_DISCHARGE_PV)
        self.assertEqual(d.charge_limit_w, 0)

    def test_an_unprofitable_peak_supplies_the_house_and_sells_nothing(self):
        day  = datetime(2026, 9, 16, tzinfo=LONDON).date()
        now  = fs._wall(LONDON, day, fs.time(16, 30))
        poor = _bands(day, now, exp={**EXPORT_P, "peak": 18.0})
        d = fs.plan(_inputs((16, 30), soc_pct=95.0, bands=poor))
        self.assertEqual(d.mode, fs.MODE_SUPPLY_HOUSE)
        self.assertEqual(d.charge_limit_w, 0)

    def test_midday_hands_the_inverter_back(self):
        d = fs.plan(_inputs((11, 0), soc_pct=60.0))
        self.assertEqual(d.mode, fs.MODE_SOLAR)
        self.assertFalse(d.owns)

    def test_no_hold_on_a_real_flux_shape_because_the_house_beats_the_sale(self):
        d = fs.plan(_inputs((15, 0), soc_pct=80.0))
        self.assertEqual(d.mode, fs.MODE_SOLAR)

    def test_even_a_rich_peak_never_holds_the_battery_beforehand(self):
        # v2.5: there used to be a hold here when the peak paid well enough.
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        now = fs._wall(LONDON, day, fs.time(15, 0))
        rich = _bands(day, now, exp={**EXPORT_P, "peak": 40.0})
        d = fs.plan(_inputs((15, 0), soc_pct=50.0, bands=rich))
        self.assertEqual(d.mode, fs.MODE_SOLAR)
        self.assertFalse(d.owns)

    def test_no_decision_outlives_its_window_or_its_lease(self):
        for hhmm, soc in (((2, 30), 30.0), ((4, 55), 30.0), ((16, 30), 95.0),
                          ((18, 50), 95.0), ((16, 30), 22.0)):
            d = fs.plan(_inputs(hhmm, soc_pct=soc))
            if not d.owns:
                continue
            life = d.decision_until - d.decision_at
            self.assertGreater(life, timedelta(0))
            self.assertLessEqual(life, timedelta(minutes=fs.MAX_DECISION_MINUTES))

    def test_a_commitment_edge_ends_the_decision_early(self):
        d = fs.plan(_inputs((16, 30), soc_pct=95.0,
                            commitments=(_axle((2026, 9, 16), 16, 17),)))
        edge = fs._wall(LONDON, datetime(2026, 9, 16).date(), fs.time(17, 0))
        self.assertLessEqual(d.decision_until, edge)

    def test_decision_at_is_the_moment_the_plan_was_made(self):
        inputs = _inputs((2, 30), soc_pct=30.0)
        d = fs.plan(inputs)
        self.assertEqual(d.decision_at, inputs.now)

    def test_every_owning_decision_has_one_direction_of_travel(self):
        for hhmm, soc in (((2, 30), 30.0), ((16, 30), 95.0), ((16, 30), 22.0),
                          ((2, 30), 99.0)):
            d = fs.plan(_inputs(hhmm, soc_pct=soc))
            if not d.owns:
                continue
            self.assertFalse(d.charge_limit_w and d.discharge_limit_w)

    def test_cutoffs_are_ordered_and_at_register_resolution(self):
        for hhmm, soc in (((2, 30), 30.0), ((16, 30), 95.0), ((16, 30), 40.0)):
            d = fs.plan(_inputs(hhmm, soc_pct=soc))
            if not d.owns:
                continue
            self.assertLessEqual(d.discharge_cutoff_pct, d.charge_cutoff_pct)
            for v in (d.charge_cutoff_pct, d.discharge_cutoff_pct):
                self.assertAlmostEqual(v * 10, round(v * 10), places=6)


class TestExecutorWouldAcceptThesePlans(unittest.TestCase):
    """Runs the REAL executor validator over real planner output."""

    def test_every_owning_decision_makes_an_acceptable_target(self):
        import tempfile

        import flux_execution as fe

        class _Raw:
            inverter_max_w = 10000

        with tempfile.TemporaryDirectory() as tmp:
            ex = fe.FluxExecutor(_Raw(), f"{tmp}/journal.json",
                                 baseline_charge_w=10000, baseline_discharge_w=10000)
            checked = 0
            cases = [((2, 30), 30.0, ()), ((3, 0), 25.0, ()), ((4, 55), 40.0, ()),
                     ((16, 30), 95.0, ()), ((18, 55), 90.0, ()), ((16, 30), 22.0, ()),
                     ((2, 30), 99.0, ()),
                     ((16, 30), 95.0, (_axle((2026, 9, 16), 18, 19),)),
                     ((2, 30), 30.0, (_axle((2026, 9, 16), 18, 19),))]
            for hhmm, soc, commitments in cases:
                inputs = _inputs(hhmm, soc_pct=soc, commitments=commitments)
                d = fs.plan(inputs)
                if not d.owns:
                    continue
                now      = inputs.now
                observed = now - timedelta(seconds=1)
                target = fe.FluxTarget(
                    decision_at=d.decision_at, decision_until=d.decision_until,
                    observed_at=observed,
                    expires_at=min(observed + timedelta(seconds=9), d.decision_until),
                    ems_mode=d.ems_mode,
                    charge_limit_w=d.charge_limit_w,
                    discharge_limit_w=d.discharge_limit_w,
                    charge_cutoff_pct=d.charge_cutoff_pct,
                    discharge_cutoff_pct=d.discharge_cutoff_pct)
                try:
                    ex._valid_target(target, now)
                except Exception as exc:          # noqa: BLE001
                    self.fail(f"{d.mode} at {hhmm} rejected by the executor: {exc}")
                checked += 1
            self.assertGreaterEqual(checked, 6)


class TestNoteKeyDedupesOnPlanNotProse(unittest.TestCase):
    """v5.110.3. `_flux_log_decision` claims "never the same line twice", and
    keyed on f"{mode}|{reason}". The reason carries a running figure that falls
    every tick, so the key never matched itself and the guard never fired once:
    310 [Flux] lines reached the Indigo event log on 18-Sep-2026, 103 of them
    between 02:00 and 05:00, one per tick, for a plan that changed four times."""

    # The real reasons, verbatim from the 18-Sep-2026 event log.
    CHEAP = ("cheap window — buying about {:.1f} kWh at 14.6p to {:.0f}%, of which "
             "0.0 kWh is what the house and its commitments need, and {:.1f} kWh "
             "is for the peak window at a 10.1p margin")
    PEAK  = ("peak window — about {:.1f} kWh is spare above what the house needs "
             "before 2am, selling at 27.7p for a 10.1p margin after losses and "
             "wear, holding {:.0f}% back")

    @staticmethod
    def _jitter(kwh):
        """The commanded power as the plugin really derives it: the energy still
        to buy, spread over the time left to buy it in, so it wanders by a watt
        or two on every tick. On the night of 18/19-Sep-2026 it ran from 316W to
        337W and changed on essentially every plan.

        THE FIXTURE MUST CARRY THIS. Every test in this class used a flat
        10000W, so none of them could express the fault that then took the whole
        window: seven green tests over a fixture that held the moving field
        still. See test_a_watt_of_jitter_is_not_a_new_plan."""
        return 316 + (int(round(kwh * 10)) % 22)

    def _charge(self, kwh, target, watts=None):
        return fs.FluxDecision(
            mode=fs.MODE_CHARGE, owns=True, ems_mode=3,
            charge_limit_w=self._jitter(kwh) if watts is None else watts,
            discharge_limit_w=0,
            charge_cutoff_pct=float(target), discharge_cutoff_pct=20.0,
            reason=self.CHEAP.format(kwh, target, kwh))

    def _export(self, kwh, floor):
        # The export branch derives its power the same way the charge branch
        # does, so it carries the same jitter.
        return fs.FluxDecision(
            mode=fs.MODE_EXPORT, owns=True, ems_mode=5,
            charge_limit_w=0, discharge_limit_w=self._jitter(kwh),
            charge_cutoff_pct=100.0, discharge_cutoff_pct=float(floor),
            reason=self.PEAK.format(kwh, floor))

    def _lines(self, decisions):
        """Replay the guard exactly as _flux_log_decision runs it, a tick every 20 s."""
        logged, said = [], None
        for n, d in enumerate(decisions):
            speak, said = fs.note_to_log(d, said, 1000.0 + 20.0 * n)
            if speak:
                logged.append(fs.describe(d))
        return logged

    def test_the_overnight_window_is_one_line_per_target_not_per_tick(self):
        """02:00-05:00 as it actually ran: the buy figure decays 8.0 -> 3.4 while
        the target moves 75 -> 73 -> 83 -> 82. Four plans, 103 ticks."""
        ticks = []
        for target, hi, lo in ((75, 8.0, 6.4), (73, 5.8, 3.4),
                               (83, 7.0, 5.2), (82, 4.6, 0.2)):
            kwh = hi
            while kwh >= lo:
                ticks.append(self._charge(kwh, target))
                kwh -= 0.1
        self.assertGreater(len(ticks), 100, "the real window was ~103 ticks")
        self.assertEqual(len(self._lines(ticks)), 4,
                         "one line per target, not one per tick")

    def test_the_peak_window_is_one_line_however_the_floor_moves(self):
        """16:00-19:00 as it ran: 19.0 kWh spare decaying to 6.3, floor 42/41/40.
        5.131.1: one line, not one per floor. CliveS, 1-Oct-2026: "I dont need to
        see these logs every minute or two" (16 lines 16:00-18:00 that day)."""
        ticks = []
        for floor, hi, lo in ((42, 19.0, 12.1), (41, 12.0, 8.1), (40, 8.0, 6.3)):
            kwh = hi
            while kwh >= lo:
                ticks.append(self._export(kwh, floor))
                kwh -= 0.1
        self.assertGreater(len(ticks), 100)
        self.assertEqual(len(self._lines(ticks)), 1)

    def test_the_old_key_could_not_dedupe_anything(self):
        """The regression this fixes. Proven, not asserted from memory."""
        ticks = [self._charge(k / 10.0, 75) for k in range(80, 64, -1)]
        old = {f"{d.mode}|{d.reason}" for d in ticks}
        self.assertEqual(len(old), len(ticks), "every tick was a distinct old key")
        self.assertEqual(len(self._lines(ticks)), 1)

    def test_a_changed_target_is_still_news(self):
        """Quieter must not mean silent: the target IS the plan."""
        self.assertEqual(len(self._lines([self._charge(8.0, 75),
                                          self._charge(7.9, 75),
                                          self._charge(7.0, 83)])), 2)

    def test_the_same_registers_with_a_different_explanation_still_logs(self):
        """MODE_SUPPLY_HOUSE explains itself two ways with identical control
        fields. Keying on control_key() alone would swallow the second."""
        def supply(why):
            return fs.FluxDecision(
                mode=fs.MODE_SUPPLY_HOUSE, owns=True, ems_mode=2,
                charge_limit_w=0, discharge_limit_w=10000,
                charge_cutoff_pct=100.0, discharge_cutoff_pct=20.0,
                reason=f"peak window, but {why}, so the battery runs the house")
        a = supply("selling does not cover what it cost to store, after losses and wear")
        b = supply("there is nothing spare above what the house and its commitments need")
        self.assertEqual(a.control_key(), b.control_key(), "premise of this test")
        self.assertEqual(len(self._lines([a, b])), 2)

    def test_a_deferral_reason_is_never_swallowed(self):
        """Deferred decisions share every control field, so only the words
        separate 'no rates' from 'not verified as Flux'."""
        def defer(why):
            return fs.FluxDecision(mode=fs.MODE_DEFER, owns=False,
                                   reason=f"no Flux decision — {why}")
        lines = self._lines([defer("the rates are stale"),
                             defer("the account is not verified as Flux")])
        self.assertEqual(len(lines), 2)

    def test_masking_does_not_collapse_different_wordings(self):
        a = fs.FluxDecision(mode=fs.MODE_HOLD, owns=False, reason="holding for 12 minutes")
        b = fs.FluxDecision(mode=fs.MODE_HOLD, owns=False, reason="holding for 3 minutes")
        c = fs.FluxDecision(mode=fs.MODE_HOLD, owns=False, reason="holding for 3 hours")
        self.assertEqual(fs.note_key(a), fs.note_key(b), "only the digits moved")
        self.assertNotEqual(fs.note_key(b), fs.note_key(c), "minutes is not hours")

    # ---- v5.110.4: the same bug, one layer down -------------------------

    def test_a_watt_of_jitter_is_not_a_new_plan(self):
        """THE REGRESSION 5.110.3 SHIPPED. Its key was control_key(), which
        carries the raw watt figure, and the commanded power is re-derived on
        every plan. So the note was keyed on a running number all over again --
        just a number that is in no sentence anybody reads.

        The real night: 143 plan notes between 02:00 and 05:00, a metronomic 27
        seconds apart, carrying five distinct sentences between them."""
        ticks = [self._charge(0.8, 41, watts=w)
                 for w in (316, 317, 319, 318, 320, 322, 321, 323)]
        self.assertEqual(len({d.control_key() for d in ticks}), len(ticks),
                         "premise: every tick was a distinct register-level plan")
        self.assertEqual(len(self._lines(ticks)), 1,
                         "one sentence, so one line")

    def test_the_night_of_18_19_september_is_two_lines(self):
        """Replayed from the event log: one hold, then a charge to 41% whose buy
        figure fell 0.8 -> 0.5 kWh while the power wandered 316W to 337W.

        143 lines went out. They carried five distinct sentences, but only TWO
        distinct plans: the four charge sentences differ in nothing but their
        digits, which is precisely what the guard exists to collapse. The target
        never moved off 41%, and a target that did move would still be a line --
        see test_a_changed_target_is_still_news."""
        ticks = [self._charge(0.0, 41)]                    # the opening hold-ish plan
        ticks[0] = fs.FluxDecision(
            mode=fs.MODE_HOLD, owns=True, ems_mode=2,
            charge_limit_w=10000, discharge_limit_w=0,
            charge_cutoff_pct=100.0, discharge_cutoff_pct=20.0,
            reason="the cheap window is open and the battery already holds "
                   "everything the day ahead is forecast to need")
        for kwh in (0.8, 0.7, 0.6, 0.5):
            for _ in range(35):                            # ~27s apart for 3 hours
                ticks.append(self._charge(kwh, 41))
                ticks.append(self._charge(kwh, 41, watts=self._jitter(kwh) + 1))
        self.assertGreater(len(ticks), 140)
        self.assertEqual(len(self._lines(ticks)), 2)

    def test_power_is_kept_only_as_a_sign(self):
        """Charging at 316W and at 9000W is the same sentence; charging and not
        charging is not."""
        a = self._charge(0.8, 41, watts=316)
        b = self._charge(0.8, 41, watts=9000)
        c = self._charge(0.8, 41, watts=0)
        self.assertEqual(fs.note_key(a), fs.note_key(b))
        self.assertNotEqual(fs.note_key(a), fs.note_key(c))

    def test_the_key_is_no_finer_than_the_message(self):
        """The note prints the target as a whole percent, so the key holds it as
        a whole percent. 41.4 and 41.2 both read '41%' and must not be two
        lines; 41 and 42 read differently and must be."""
        self.assertEqual(fs.note_key(self._charge(0.8, 41.4)),
                         fs.note_key(self._charge(0.8, 41.2)))
        self.assertNotEqual(fs.note_key(self._charge(0.8, 41)),
                            fs.note_key(self._charge(0.8, 42)))

    def test_note_key_does_not_use_control_key(self):
        """Guard the wiring, not the wording: control_key() is the register
        identity and must never be what a sentence is keyed on."""
        import ast, inspect
        tree = ast.parse(inspect.getsource(fs.note_key))
        called = {n.func.attr for n in ast.walk(tree)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        self.assertNotIn("control_key", called)


class TestANoteIsNotLoggedInAndOut(unittest.TestCase):
    """v5.154.1. The guard compared a note with the one before it, so two notes that took
    turns wrote a line at every change: 17 from 02:59 to 03:06 on 22-Dec-2026, 11 on 3-Dec,
    and 9 on 4-Dec and 11-Dec. The words that came and went were "About 0.5 kWh of
    it cannot be bought in the time left before 04:58", on a shortfall at MIN_TRADE_KWH."""

    LATE = "cannot be bought in the time left"

    @staticmethod
    def _old_rule(ticks):
        """How every version before this one chose: not the same as the one before it."""
        logged, last = [], None
        for at, d in ticks:
            key = fs.note_key(d)
            if key != last:
                logged.append((at, fs.describe(d)))
            last = key
        return logged

    @staticmethod
    def _said(ticks):
        logged, said = [], None
        for at, d in ticks:
            speak, said = fs.note_to_log(d, said, at)
            if speak:
                logged.append((at, fs.describe(d)))
        return logged

    def _charge_from(self, hhmm, soc, takes_w):
        """The planner's own decisions, tick by tick to the end of the window, for a battery
        that takes a little less than the 10 kW it is offered. The battery's charge is read
        to 0.1%, as the inverter gives it. That step is what sends the shortfall to and fro."""
        day = (2026, 12, 22)
        d = datetime(*day, tzinfo=LONDON).date()
        site = _site(import_limit_w=16000, reserve_pct=15.0)
        now, end = (fs._wall(LONDON, d, fs.time(*t)) for t in (hhmm, (4, 58)))
        kwh, ticks = site.capacity_kwh * soc / 100.0, []
        while now < end:
            inputs = _inputs(hhmm, soc_pct=round(100.0 * kwh / site.capacity_kwh, 1), day=day,
                             site=site, pv=_pv(d, 6.0, 9, 15), house=_profile(25.5))
            decision = fs.plan(fs.replace(inputs, now=now))
            ticks.append((now.timestamp(), decision))
            if decision.mode == fs.MODE_CHARGE:
                kwh += min(decision.charge_limit_w, takes_w) / 1000.0 * 20.0 / 3600.0 * 0.97
            now += timedelta(seconds=20)
        return ticks

    def test_a_night_whose_shortfall_sits_on_the_threshold(self):
        """The fault, made by the planner itself and not by a sentence typed in here."""
        ticks = self._charge_from((4, 0), 72.8, 9400)
        self.assertGreater(len(self._old_rule(ticks)), 5, "the fault this test is for is not in the fixture")
        lines = self._said(ticks)
        self.assertEqual([self.LATE in line for _at, line in lines], [False, True],
                         "the plan, then the shortfall, once each")

    @staticmethod
    def _note(reason, mode=None, ems=3, charge=9000, discharge=0, target=100.0):
        return fs.FluxDecision(mode=mode or fs.MODE_CHARGE, owns=True, ems_mode=ems,
                               charge_limit_w=charge, discharge_limit_w=discharge,
                               charge_cutoff_pct=target, discharge_cutoff_pct=20.0, reason=reason)

    def test_a_sale_that_stops_and_starts_again_says_so_each_time(self):
        """The inverter is told something different each time, so each one is an event."""
        sale = self._note("peak window - about 4.0 kWh is spare", fs.MODE_EXPORT, 5, 0, 10000)
        stop = self._note("peak window, but there is nothing spare", fs.MODE_SUPPLY_HOUSE, 2, 0, 10000)
        self.assertEqual(len(self._said([(0, sale), (20, stop), (40, sale), (60, stop)])), 4)

    def _pair(self):
        return self._note("buying 5 kWh"), self._note("buying 5 kWh, and some of it is late")

    def _times(self, ticks):
        return [at for at, _line in self._said(ticks)]

    def test_an_earlier_note_that_is_back_for_good_is_logged_after_a_quarter_of_an_hour(self):
        """Or the wrong one would stand as the last line for the rest of the window."""
        a, b = self._pair()
        ticks = [(0, a), (20, b)] + [(at, a) for at in range(40, 3600, 20)]
        self.assertEqual(self._times(ticks), [0, 20, 920], "15 minutes after b was last true")

    def test_the_wait_starts_again_each_time_the_last_one_is_true(self):
        """Two notes that take turns, 14 minutes each, for three hours."""
        a, b = self._pair()
        ticks = [(at, a if (at // 840) % 2 == 0 else b) for at in range(0, 10800, 20)]
        self.assertGreater(len(self._old_rule(ticks)), 10)
        self.assertEqual(self._times(ticks), [0, 840])

    def test_three_notes_that_take_turns_are_logged_once_each(self):
        """The 22-Dec night had three. Remembering only the last two would let them all by."""
        notes = [self._note(f"for reason {w}") for w in ("one", "two", "three")]
        ticks = [(20 * n, notes[n % 3]) for n in range(540)]
        self.assertEqual(self._times(ticks), [0, 20, 40])

    def test_the_last_line_is_never_out_of_date_for_longer_than_the_limit(self):
        """Two of three take turns and the one logged last never comes back. A wait that ran
        from when the note now true began would start again at each turn, and never end."""
        a, b, c = (self._note(f"for reason {w}") for w in ("one", "two", "three"))
        ticks = [(0, a), (20, b), (40, c)] + [(at, a if (at // 300) % 2 == 0 else b) for at in range(60, 10800, 20)]
        self.assertEqual(self._times(ticks), [0, 20, 40, 940])

    def test_what_was_logged_before_is_still_known_after_one_is_logged_again(self):
        a, b = self._pair()
        ticks = [(0, a), (20, b)] + [(at, a) for at in range(40, 1000, 20)] + [(1000, b), (1020, a), (1040, b)]
        self.assertEqual(self._times(ticks), [0, 20, 920])

    def test_a_target_that_comes_and_goes_is_logged_once_each(self):
        """The target is in the note, so a new one speaks; two that take turns do not."""
        a, b = self._note("to 99%", target=99.0), self._note("to 100%", target=100.0)
        self.assertEqual(self._times([(0, a), (20, b), (40, a), (60, b), (80, a)]), [0, 20])

    def test_a_deferral_that_comes_back_is_logged_each_time(self):
        """No decision and the resting state ask the same of the inverter. The mode parts them."""
        wait = self._note("no prices yet", fs.MODE_DEFER, None, 0, 0)
        rest = self._note("outside the windows", fs.MODE_SOLAR, None, 0, 0)
        self.assertEqual(self._times([(0, wait), (20, rest), (40, wait), (60, rest)]), [0, 20, 40, 60])

    def test_any_change_in_what_the_inverter_is_asked_to_do_starts_afresh(self):
        """Each of the four parts of a spell by itself, in the same words."""
        was = dict(mode=fs.MODE_CHARGE, ems=3, charge=9000, discharge=0)
        for part, other in (("mode", fs.MODE_HOLD), ("ems", 2), ("charge", 0), ("discharge", 9000)):
            x, y = self._note("same words", **was), self._note("same words", **{**was, part: other})
            with self.subTest(part):
                self.assertEqual(self._times([(0, x), (20, y), (40, x), (60, y)]), [0, 20, 40, 60])

    def test_the_first_note_is_logged_however_nothing_yet_is_stored(self):
        """An error here would stop the pass that sets the inverter, not only the line."""
        for nothing in (None, "", {}):
            self.assertTrue(fs.note_to_log(self._note("first"), nothing, 0.0)[0])

    def test_a_clock_put_back_does_not_leave_it_waiting(self):
        a, b = self._pair()
        ticks = [(9000, a), (9020, b), (100, a), (980, a), (1000, a)]
        self.assertEqual(self._times(ticks), [9000, 9020, 1000])


# ================================================================
# Free-import windows (v5.112.0) — a booked Weekend Happy Hour in the walk
# ================================================================

SUNDAY = (2026, 9, 20)


def _free(day, start_h, end_h, kw=10.0):
    """A booked free-import window, shaped the way plugin._flux_commitments makes it."""
    d = datetime(*day, tzinfo=LONDON).date() if isinstance(day, tuple) else day
    start = fs._wall(LONDON, d, fs.time(start_h, 0))
    end   = fs._wall(LONDON, d, fs.time(end_h, 0))
    hours = (end - start).total_seconds() / 3600.0
    return fs.EventCommitment(source="octopus", kind="import", start=start, end=end,
                              energy_kwh=kw * hours, event_id=f"hh-{start_h}")


def _sim(day=SUNDAY, pv_kwh=12.0, commitments=(), site=None, daily_kwh=24.0):
    d = datetime(*day, tzinfo=LONDON).date()
    return fs.SimInputs(site=site or _site(), house=_profile(daily_kwh),
                        pv=_pv(d, pv_kwh), commitments=tuple(commitments))


def _at(day, h, m=0):
    return fs._wall(LONDON, datetime(*day, tzinfo=LONDON).date(), fs.time(h, m))


class TestFreeImportWindows(unittest.TestCase):
    """Before v5.112.0 a Happy Hour reached the planner as an 'import' commitment
    and was then never read, so the overnight charge bought the room the free
    hour needed. These pin the walk, the charge plan and the spill count."""

    def test_the_old_tuple_is_unchanged_for_every_existing_caller(self):
        s = _sim(pv_kwh=20.0)
        steps = fs.build_steps(s, _at(SUNDAY, 5), _at(SUNDAY, 23))
        old = fs.run_steps(s.site, steps, 20.0)
        new = fs.walk(s.site, steps, 20.0)
        self.assertEqual(old, (new.end_kwh, new.min_kwh, new.unmet_kwh, new.max_kwh))

    def test_a_free_hour_fills_at_the_charge_limit_and_the_house_runs_on_the_grid(self):
        s = _sim(pv_kwh=0.0, commitments=(_free(SUNDAY, 13, 14),))
        steps = fs.build_steps(s, _at(SUNDAY, 13), _at(SUNDAY, 14))
        r = fs.walk(s.site, steps, 10.0)
        eff = s.site.one_way_efficiency
        # 10 kW for an hour, grid-side, and not a kWh of it spent on the house.
        self.assertAlmostEqual(r.free_in_kwh, 10.0, places=6)
        self.assertAlmostEqual(r.end_kwh, 10.0 + 10.0 * eff, places=6)
        self.assertAlmostEqual(r.min_kwh, 10.0, places=6)

    def test_without_the_window_the_same_hour_drains_the_battery(self):
        s = _sim(pv_kwh=0.0)
        steps = fs.build_steps(s, _at(SUNDAY, 13), _at(SUNDAY, 14))
        r = fs.walk(s.site, steps, 10.0)
        self.assertLess(r.end_kwh, 10.0)
        self.assertEqual(r.free_in_kwh, 0.0)

    def test_the_sun_goes_first_and_shares_the_one_charge_limit(self):
        """Free grid energy tops up what the sun leaves of the charge limit. Both
        cannot have the whole 10 kW, or the plan banks energy the inverter could
        never move."""
        d = datetime(*SUNDAY, tzinfo=LONDON).date()
        buckets = {f"{d:%Y-%m-%d} {h:02d}:00:00": (4500.0 if h == 13 else 0.0)
                   for h in range(24)}
        s = fs.SimInputs(site=_site(), house=_profile(24.0),
                         pv=fs.HourlyPvForecast(buckets, LONDON),
                         commitments=(_free(SUNDAY, 13, 14),))
        r = fs.walk(s.site, fs.build_steps(s, _at(SUNDAY, 13), _at(SUNDAY, 14)), 5.0)
        # 4.5 kWh of sun, 1 kWh of it straight to the house: 3.5 in from the sun,
        # so 6.5 from the grid fills the 10 kW limit.
        self.assertAlmostEqual(r.free_in_kwh, 6.5, places=6)
        self.assertAlmostEqual(r.spill_kwh, 0.0, places=6)

    def test_a_full_battery_takes_nothing_free_and_spills_the_sun(self):
        cap = _site().capacity_kwh
        s = _sim(pv_kwh=27.0, commitments=(_free(SUNDAY, 12, 13),))
        r = fs.walk(s.site, fs.build_steps(s, _at(SUNDAY, 12), _at(SUNDAY, 13)), cap)
        self.assertEqual(r.free_in_kwh, 0.0)
        self.assertAlmostEqual(r.spill_kwh, 3.0 - 1.0, places=6)   # 3 kWh an hour of sun, 1 to the house

    def test_a_free_window_is_not_counted_beside_an_export_commitment(self):
        """The manager fails closed when a turn-down and a Happy Hour coincide.
        A plan that banked the free energy anyway would rest on an import the
        manager is going to refuse."""
        s = _sim(pv_kwh=0.0, commitments=(_free(SUNDAY, 13, 14),
                                          _axle(SUNDAY, 13, 14, kw=4.0)))
        r = fs.walk(s.site, fs.build_steps(s, _at(SUNDAY, 13), _at(SUNDAY, 14)), 20.0)
        self.assertEqual(r.free_in_kwh, 0.0)
        self.assertLess(r.end_kwh, 20.0)

    def test_sun_sent_out_on_purpose_is_not_spill(self):
        """In an export decision's no-charge regime the PV goes to the grid by
        design. Counting it as spill would read a planned sale as waste."""
        s = _sim(pv_kwh=27.0)
        steps = fs.build_steps(s, _at(SUNDAY, 12), _at(SUNDAY, 13))
        r = fs.walk(s.site, steps, 10.0, no_charge_until=_at(SUNDAY, 13))
        self.assertEqual(r.spill_kwh, 0.0)

    def test_the_overnight_charge_leaves_room_for_a_booked_free_hour(self):
        """The fault this release exists for: a dull Sunday, 02:30, two booked
        free hours at 1pm. The charge must buy less, not fill the battery."""
        plain  = fs.plan(_inputs((2, 30), soc_pct=30.0, day=SUNDAY,
                                 pv=_pv(datetime(*SUNDAY, tzinfo=LONDON).date(), 10.0)))
        booked = fs.plan(_inputs((2, 30), soc_pct=30.0, day=SUNDAY,
                                 pv=_pv(datetime(*SUNDAY, tzinfo=LONDON).date(), 10.0),
                                 commitments=(_free(SUNDAY, 13, 15),)))
        self.assertEqual(plain.mode, fs.MODE_CHARGE)
        bought_with = booked.planned_kwh if booked.mode == fs.MODE_CHARGE else 0.0
        self.assertLess(bought_with, plain.planned_kwh - 10.0)
        self.assertIn("free Happy Hour electricity", booked.reason)

    def test_the_charge_plan_says_nothing_about_free_power_when_none_is_booked(self):
        d = fs.plan(_inputs((2, 30), soc_pct=30.0, day=SUNDAY))
        self.assertNotIn("Happy Hour", d.reason)

    def test_the_household_floor_is_still_protected_before_the_free_hour(self):
        """Leaving room must never mean arriving at the free hour below the
        reserve: the house still runs on the battery from 5am until then."""
        sim = _sim(pv_kwh=0.0, commitments=(_free(SUNDAY, 13, 15),))
        floor = _site().capacity_kwh * 0.20
        need, infeasible = fs.required_start_kwh(sim, _at(SUNDAY, 5),
                                                 _at(SUNDAY, 13), floor)
        r = fs.walk(sim.site, fs.build_steps(sim, _at(SUNDAY, 5), _at(SUNDAY, 13)), need)
        self.assertEqual(infeasible, 0.0)
        self.assertGreaterEqual(r.min_kwh, floor - 1e-6)
        # 8 hours of a 1 kW house, less nothing from the sun
        self.assertAlmostEqual(need - floor, 8.0 / sim.site.one_way_efficiency, places=3)



class TestNoPeakExportAfterADayRateBuy(unittest.TestCase):
    """v2.3 (CliveS, 26-Sep-2026): "If this happens again then the 4-7pm export
    should be cancelled instead of importing at 24p as we only get 27p export so
    with losses nothing is gained." A day that has bought at the day rate runs the
    house from the battery through the peak and sells nothing."""

    def test_a_full_battery_exports_on_an_ordinary_day(self):
        d = fs.plan(_inputs((16, 30), soc_pct=95.0))
        self.assertEqual(d.mode, fs.MODE_EXPORT)

    def test_the_same_battery_does_not_export_after_a_day_rate_buy(self):
        d = fs.plan(_inputs((16, 30), soc_pct=95.0, day_rate_import_today=True))
        self.assertEqual(d.mode, fs.MODE_SUPPLY_HOUSE)
        self.assertNotEqual(d.ems_mode, fs.EMS_DISCHARGE_PV)
        self.assertGreater(d.discharge_limit_w, 0, "the battery must still run the house")
        self.assertIn("day rate", d.reason)

    def test_a_sunny_peak_after_a_day_rate_buy_still_banks_the_solar(self):
        day = datetime(2026, 9, 16, tzinfo=LONDON).date()
        d = fs.plan(_inputs((16, 30), soc_pct=95.0, day_rate_import_today=True,
                            pv=_pv(day, 60.0, first_hour=8, last_hour=19)))
        self.assertEqual(d.mode, fs.MODE_SOLAR)
        self.assertFalse(d.owns)
        self.assertIn("day rate", d.reason)

    def test_the_cheap_window_charge_is_unaffected(self):
        plain = fs.plan(_inputs((2, 30), soc_pct=25.0))
        flag  = fs.plan(_inputs((2, 30), soc_pct=25.0, day_rate_import_today=True))
        self.assertEqual(plain.control_key(), flag.control_key())

class TestTheBatteryIsNeverStoppedInTheDay(unittest.TestCase):
    """v2.5. CliveS, 27-Sep-2026: "at no point during the day should the battery be
    stopped, there is no reason to do so, if we cant export for the 3 hours due to
    lack of battery then dont export." On 27-Sep the run-up hold stopped a 93%
    battery from 3pm to 4pm while the house imported at 24.4p."""

    # The real region F Flux rates and the configured wear on that day.
    IMP = {"cheap": 14.62, "day": 24.35, "peak": 34.10}
    EXP = {"cheap": 4.21,  "day": 9.71,  "peak": 27.69}
    DAY = datetime(2026, 9, 27, tzinfo=LONDON).date()

    def _real(self, hhmm, soc, exp=None, **over):
        now = fs._wall(LONDON, self.DAY, fs.time(*hhmm))
        kw = dict(bands=_bands(self.DAY, now, imp=self.IMP, exp=exp or self.EXP),
                  site=_site(wear_p_per_kwh=2.0),
                  house=_profile(22.0), pv=_pv(self.DAY, 7.0, first_hour=8,
                                               last_hour=18),
                  flows=_flows(pv_w=1000.0, house_w=3200.0, grid_w=2200.0),
                  commitments=(_axle(self.DAY, 18, 19),))
        kw.update(over)
        return _inputs(hhmm, soc_pct=soc, day=(2026, 9, 27), **kw)

    def _day_times(self):
        """05:00 to 01:30, every half hour: all of the day that is not cheap."""
        for h in list(range(5, 24)) + [0, 1]:
            for m in (0, 30):
                yield (h, m)

    def test_the_27_september_battery_runs_the_house(self):
        d = fs.plan(self._real((15, 0), 93.5))
        self.assertFalse(d.owns)
        self.assertEqual(d.mode, fs.MODE_SOLAR)

    def test_no_owning_decision_outside_the_cheap_window_stops_the_battery(self):
        rich = {**self.EXP, "peak": 60.0}
        checked = 0
        for hhmm in self._day_times():
            for soc in (22.0, 35.0, 55.0, 75.0, 95.0):
                for exp in (self.EXP, rich):
                    d = fs.plan(self._real(hhmm, soc, exp=exp))
                    self.assertNotEqual(d.mode, fs.MODE_HOLD, (hhmm, soc))
                    if d.owns:
                        checked += 1
                        self.assertGreater(d.discharge_limit_w, 0, (hhmm, soc, d.reason))
        self.assertGreater(checked, 0, "the peak must own something to check")

    def test_a_battery_too_low_to_sell_runs_the_house_in_the_peak(self):
        d = fs.plan(self._real((16, 30), 35.0))
        self.assertNotEqual(d.mode, fs.MODE_EXPORT)
        if d.owns:
            self.assertGreater(d.discharge_limit_w, 0)

    def test_the_peak_still_sells_what_is_spare(self):
        d = fs.plan(self._real((16, 30), 93.5))
        self.assertEqual(d.mode, fs.MODE_EXPORT)
        self.assertGreater(d.discharge_limit_w, 0)

    def test_the_cheap_window_may_still_hold(self):
        # 02:00-05:00 is the one time the battery may stand still: the house then
        # draws at the cheap rate rather than spending the day's charge.
        d = fs.plan(self._real((3, 0), 99.0))
        self.assertIn(d.mode, (fs.MODE_HOLD, fs.MODE_CHARGE))


class TestAxleEventCover(unittest.TestCase):
    """v2.5. CliveS, 27-Sep-2026: an Axle event is the one exception to buying
    nothing in the day: "if that cannot be covered then an import to cover it so
    that the VPP runs fully and we have enough to get to 2am, this should also be
    sorted out in the 2-5am import to cover it"."""

    IMP = {"cheap": 14.62, "day": 24.35, "peak": 34.10}
    EXP = {"cheap": 4.21,  "day": 9.71,  "peak": 27.69}
    DAY = datetime(2026, 9, 27, tzinfo=LONDON).date()

    def _in(self, hhmm, soc, commitments=None, **over):
        now = fs._wall(LONDON, self.DAY, fs.time(*hhmm))
        kw = dict(bands=_bands(self.DAY, now, imp=self.IMP, exp=self.EXP),
                  site=_site(wear_p_per_kwh=2.0), house=_profile(22.0),
                  pv=_pv(self.DAY, 7.0, first_hour=8, last_hour=18),
                  commitments=(commitments if commitments is not None
                               else (_axle(self.DAY, 18, 19),)))
        kw.update(over)
        return _inputs(hhmm, soc_pct=soc, day=(2026, 9, 27), **kw)

    def test_the_cover_keeps_a_margin_above_the_reserve(self):
        # 5.125.4: charged to its target, the walk to 2am stays COVER_MARGIN_KWH
        # above the reserve, not merely at it.
        inputs = self._in((14, 30), 25.0)
        c = fs.event_cover(inputs)
        until = fs.next_cheap_start(inputs.now, LONDON)
        start = c.target_pct / 100.0 * _site().capacity_kwh
        _end, low, _unmet, _high = fs.simulate(inputs, start, inputs.now, until)
        self.assertGreaterEqual(low, _site().capacity_kwh * 0.20 + fs.COVER_MARGIN_KWH - 0.05)

    def test_no_event_no_cover(self):
        self.assertIsNone(fs.event_cover(self._in((11, 0), 25.0, commitments=())))

    def test_a_full_battery_needs_no_cover(self):
        self.assertIsNone(fs.event_cover(self._in((15, 0), 93.5)))

    def test_a_short_battery_is_covered_before_the_peak_at_the_day_rate(self):
        c = fs.event_cover(self._in((11, 0), 25.0))
        self.assertIsNotNone(c)
        self.assertEqual(c.deadline.astimezone(LONDON).hour, 16,
                         "an event in the peak is covered before 4pm")
        self.assertGreater(c.needed_kwh, c.arriving_kwh)
        self.assertGreater(c.buy_kwh, fs.MIN_TRADE_KWH)
        self.assertFalse(c.active, "11am is too early; the forecast may yet cover it")
        self.assertLess(c.start_by, c.deadline)

    def test_it_becomes_active_once_its_start_time_has_passed(self):
        # The battery is held at 25% here while the clock moves, which the house
        # never does, so check a time well past the start rather than the minute.
        early = fs.event_cover(self._in((11, 0), 25.0))
        self.assertLess(early.start_by.astimezone(LONDON).hour, 15)
        late = fs.event_cover(self._in((15, 0), 25.0))
        self.assertTrue(late.active)
        self.assertLessEqual(late.target_pct, 100.0)
        charge_h = late.buy_kwh / (_site().charge_power_w / 1000.0)
        self.assertAlmostEqual(
            (late.deadline - late.start_by).total_seconds() / 3600.0,
            charge_h + fs.COVER_LEAD_MINUTES / 60.0, places=2)   # buy_kwh is rounded

    def test_the_cover_holds_the_event_and_the_house_to_2am(self):
        c = fs.event_cover(self._in((14, 30), 25.0))
        inputs = self._in((14, 30), 25.0)
        until = fs.next_cheap_start(inputs.now, LONDON)
        floor = _site().capacity_kwh * 0.20
        # Charged to target now, the walk from here to 2am never dips below the
        # reserve and meets the whole event.
        start = c.target_pct / 100.0 * _site().capacity_kwh
        _end, low, unmet, _high = fs.simulate(inputs, start, inputs.now, until)
        self.assertGreaterEqual(low, floor - 0.05)
        self.assertLess(unmet, 0.05)

    def test_an_event_outside_the_peak_is_covered_by_its_own_start(self):
        c = fs.event_cover(self._in((10, 0), 22.0,
                                    commitments=(_axle(self.DAY, 13, 14),)))
        self.assertIsNotNone(c)
        self.assertEqual(c.deadline.astimezone(LONDON).hour, 13)

    def test_a_saving_session_is_not_an_axle_event(self):
        session = fs.EventCommitment(
            source="octopus", kind="export",
            start=fs._wall(LONDON, self.DAY, fs.time(18, 0)),
            end=fs._wall(LONDON, self.DAY, fs.time(19, 0)), energy_kwh=4.0)
        self.assertIsNone(fs.event_cover(self._in((14, 30), 25.0,
                                                  commitments=(session,))))

    def test_a_running_event_is_the_drivers_business(self):
        self.assertIsNone(fs.event_cover(self._in((18, 30), 25.0)))

    def test_missing_inputs_mean_no_cover_never_an_exception(self):
        self.assertIsNone(fs.event_cover(self._in((14, 30), 25.0, pv=None)))
        self.assertIsNone(fs.event_cover(self._in((14, 30), None)))

    def test_the_2am_charge_already_buys_for_an_announced_event(self):
        with mock.patch.object(fs, "CHARGE_MARGIN_KWH", 0.0), \
             mock.patch.object(fs, "DULL_DAY_FILL_PV_KWH", 0.0):   # sizing only (v2.16, v2.19)
            plain = fs.plan(self._in((2, 30), 25.0, commitments=()))
            event = fs.plan(self._in((2, 30), 25.0))
        self.assertEqual(event.mode, fs.MODE_CHARGE)
        self.assertGreater(event.charge_cutoff_pct, plain.charge_cutoff_pct)


class TestThePeakSaleServesTheSession(unittest.TestCase):
    """v2.6. CliveS, 28-Sep-2026: "yes line the peak sale up with the session".
    On a winter day the spare runs out about 90 minutes into the 4pm sale, so a
    5:30pm session got 1.4 kWh of it. The sale now keeps the session's share."""

    IMP = {"cheap": 14.62, "day": 24.35, "peak": 34.10}
    EXP = {"cheap": 4.21,  "day": 9.71,  "peak": 27.69}
    DAY = datetime(2026, 12, 14, tzinfo=LONDON).date()

    def _in(self, hhmm, soc, sessions=()):
        now = fs._wall(LONDON, self.DAY, fs.time(*hhmm))
        prio = tuple((fs._wall(LONDON, self.DAY, fs.time(*a)),
                      fs._wall(LONDON, self.DAY, fs.time(*b))) for a, b in sessions)
        return _inputs(hhmm, soc_pct=soc, day=(2026, 12, 14),
                       bands=_bands(self.DAY, now, imp=self.IMP, exp=self.EXP),
                       site=_site(wear_p_per_kwh=2.0), house=_profile(24.0),
                       pv=_pv(self.DAY, 2.0, first_hour=9, last_hour=15),
                       sale_priority=prio)

    SESSION = (((17, 30), (18, 30)),)

    def test_without_a_session_the_sale_is_unchanged(self):
        plain = fs.plan(self._in((16, 0), 70.0))
        self.assertEqual(plain.mode, fs.MODE_EXPORT)

    def test_before_the_session_only_the_rest_is_sold(self):
        plain = fs.plan(self._in((16, 0), 70.0))
        held = fs.plan(self._in((16, 0), 70.0, self.SESSION))
        self.assertAlmostEqual(held.planned_kwh, plain.planned_kwh - 4.0, places=1)
        self.assertGreater(held.discharge_cutoff_pct, plain.discharge_cutoff_pct)
        self.assertIn("Saving Session", held.reason)
        self.assertLessEqual(held.decision_until,
                             fs._wall(LONDON, self.DAY, fs.time(17, 30)))

    def test_a_small_spare_is_all_kept_and_the_battery_runs_the_house(self):
        d = fs.plan(self._in((16, 0), 58.0, self.SESSION))
        self.assertEqual(d.mode, fs.MODE_SUPPLY_HOUSE)
        self.assertGreater(d.discharge_limit_w, 0, "the battery keeps running the house")
        self.assertIn("kept for the Saving Session at 17:30", d.reason)

    def test_in_the_session_it_sells_at_the_limit(self):
        d = fs.plan(self._in((17, 30), 58.0, self.SESSION))
        self.assertEqual(d.mode, fs.MODE_EXPORT)
        self.assertEqual(d.discharge_limit_w, _site().discharge_power_w)
        plain = fs.plan(self._in((17, 30), 58.0))
        self.assertEqual(d.planned_kwh, plain.planned_kwh)

    def test_plenty_of_spare_still_sells_from_4pm(self):
        d = fs.plan(self._in((16, 0), 99.0, self.SESSION))
        self.assertEqual(d.mode, fs.MODE_EXPORT)
        self.assertEqual(d.discharge_limit_w, _site().discharge_power_w)

    def test_a_session_outside_the_peak_changes_nothing(self):
        plain = fs.plan(self._in((16, 0), 70.0))
        late = fs.plan(self._in((16, 0), 70.0, (((20, 0), (21, 0)),)))
        self.assertEqual(plain.control_key(), late.control_key())

    def test_a_malformed_window_is_ignored(self):
        bad = self._in((16, 0), 70.0)
        bad = fs.FluxInputs(**{**bad.__dict__, "sale_priority": (("x", "y"),)})
        self.assertEqual(fs.plan(bad).mode, fs.MODE_EXPORT)


class TestTheSessionHoldbackAgreesWithAxle(unittest.TestCase):
    """v2.8. 30-Sep-2026: an Axle event and a Saving Session both ran 18:00-19:00. The
    holdback reserved 4 kWh for the session on top of the Axle event's own 4 kWh, so the
    4pm sale stopped after about 2 kWh; and while it held, the sale flipped between export
    and a hand-back 12 times in 33 minutes (16:43-17:16)."""

    DAY = datetime(2026, 9, 30, tzinfo=LONDON).date()
    SESSION = (((18, 0), (19, 0)),)

    def _in(self, hhmm, soc, sessions=SESSION, axle=(), pv_kwh=5.0):
        now = fs._wall(LONDON, self.DAY, fs.time(*hhmm))
        prio = tuple((fs._wall(LONDON, self.DAY, fs.time(*a)),
                      fs._wall(LONDON, self.DAY, fs.time(*b))) for a, b in sessions)
        return _inputs(hhmm, soc_pct=soc, day=(2026, 9, 30),
                       bands=_bands(self.DAY, now, imp={"cheap": 14.62, "day": 24.35, "peak": 34.10},
                                    exp={"cheap": 4.21, "day": 9.71, "peak": 27.69}),
                       site=_site(wear_p_per_kwh=2.0), house=_profile(21.0),
                       pv=_pv(self.DAY, pv_kwh, first_hour=8, last_hour=18),
                       commitments=tuple(_axle(self.DAY, a, b) for a, b in axle),
                       sale_priority=prio)

    def test_an_axle_event_over_the_session_needs_no_extra_hold(self):
        inputs = self._in((16, 30), 62.0, axle=((18, 19),))
        hold, _first = fs._sale_priority_holdback(inputs, fs._wall(LONDON, self.DAY, fs.time(19, 0)))
        self.assertEqual(hold, 0.0)

    def test_the_same_session_alone_still_holds_its_four_kwh(self):
        inputs = self._in((16, 30), 62.0)
        hold, first = fs._sale_priority_holdback(inputs, fs._wall(LONDON, self.DAY, fs.time(19, 0)))
        self.assertAlmostEqual(hold, 4.0, places=1)
        self.assertEqual(first.astimezone(LONDON).hour, 18)

    def test_with_axle_the_sale_before_it_is_larger_than_without(self):
        with_axle = fs.plan(self._in((16, 30), 66.0, axle=((18, 19),)))
        alone = fs.plan(self._in((16, 30), 66.0, axle=((18, 19),), sessions=()))
        self.assertEqual(with_axle.control_key(), alone.control_key(),
                         "the session must not change a sale an Axle event already covers")

    def test_half_covered_window_holds_only_the_rest(self):
        # An Axle event for half the session hour: the other half still needs 2 kWh.
        half = fs.EventCommitment(source="axle", kind="export",
                                  start=fs._wall(LONDON, self.DAY, fs.time(18, 0)),
                                  end=fs._wall(LONDON, self.DAY, fs.time(18, 30)),
                                  energy_kwh=2.0, event_id="axle-half")
        inputs = fs.FluxInputs(**{**self._in((16, 30), 62.0).__dict__, "commitments": (half,)})
        hold, _f = fs._sale_priority_holdback(inputs, fs._wall(LONDON, self.DAY, fs.time(19, 0)))
        self.assertAlmostEqual(hold, 2.0, places=1)

    def test_holding_for_a_session_never_hands_back_to_the_solar_manager(self):
        # The roof is still generating and the spare hovers around the trade threshold.
        # Every one of these must keep the inverter: a hand-back banked the surplus,
        # lifted the spare, and started the sale again.
        for soc in range(45, 75):
            d = fs.plan(self._in((16, 45), float(soc), pv_kwh=30.0))
            self.assertNotEqual(d.mode, fs.MODE_SOLAR, (soc, d.reason))
            self.assertTrue(d.owns, (soc, d.reason))

    def test_the_decision_does_not_flip_as_the_spare_crosses_the_threshold(self):
        modes = [fs.plan(self._in((16, 45), soc / 10.0, pv_kwh=30.0)).mode
                 for soc in range(450, 750, 2)]
        flips = sum(1 for a, b in zip(modes, modes[1:]) if a != b)
        self.assertLessEqual(flips, 1, "export -> supply_house once as the spare falls")
        self.assertNotIn(fs.MODE_SOLAR, modes)

    def test_without_a_session_a_sun_still_up_still_hands_back(self):
        # Unchanged behaviour: nothing to hold for, nothing spare, roof generating.
        d = fs.plan(self._in((16, 45), 40.0, sessions=(), pv_kwh=30.0))
        self.assertEqual(d.mode, fs.MODE_SOLAR)


class TestTheNightlyMinimumCharge(unittest.TestCase):
    """v2.9. CliveS, 30-Sep-2026: "i want the battery to be topped up to at least 50%
    every night on cheap rate" and "skip free-hour days"."""

    DAY = datetime(2026, 9, 30, tzinfo=LONDON).date()

    def _in(self, hhmm, soc, pv_kwh=40.0, free=(), **over):
        # 40 kWh: bright enough that the plan alone stops short of 50% from a low start.
        commitments = tuple(
            fs.EventCommitment(source="octopus", kind="import",
                               start=fs._wall(LONDON, self.DAY, fs.time(a, 0)),
                               end=fs._wall(LONDON, self.DAY, fs.time(b, 0)),
                               energy_kwh=10.0 * (b - a), event_id=f"hh-{a}")
            for a, b in free)
        return _inputs(hhmm, soc_pct=soc, day=(2026, 9, 30), commitments=commitments,
                       pv=_pv(self.DAY, pv_kwh, first_hour=8, last_hour=18), **over)

    def _minimum_off(self, inputs):
        saved, fs.CHARGE_MIN_PCT = fs.CHARGE_MIN_PCT, 0.0
        try:
            return fs.plan(inputs)
        finally:
            fs.CHARGE_MIN_PCT = saved

    def test_the_minimum_is_fifty_percent(self):
        self.assertEqual(fs.CHARGE_MIN_PCT, 50.0)

    def test_a_bright_forecast_no_longer_leaves_the_battery_below_it(self):
        # 30-Sep: 22% at 2am and a bright forecast bought only to 43%.
        inputs = self._in((2, 0), 21.7)
        without = self._minimum_off(inputs)
        with_it = fs.plan(inputs)
        self.assertEqual(with_it.mode, fs.MODE_CHARGE)
        self.assertGreaterEqual(with_it.charge_cutoff_pct, 50.0)
        self.assertLess(without.charge_cutoff_pct if without.mode == fs.MODE_CHARGE else 0.0, 50.0)
        self.assertIn("50% minimum", with_it.reason)

    def test_power_is_sized_to_reach_it_by_five(self):
        d = fs.plan(self._in((4, 0), 30.0))
        need = (50.0 - 30.0) / 100.0 * _site().capacity_kwh / _site().one_way_efficiency
        self.assertGreaterEqual(d.charge_limit_w / 1000.0 * 1.0, need - 0.05)
        self.assertLessEqual(d.charge_limit_w, _site().charge_power_w)

    def test_a_battery_already_above_it_is_left_to_the_plan(self):
        inputs = self._in((2, 30), 60.0)
        self.assertEqual(fs.plan(inputs).control_key(), self._minimum_off(inputs).control_key())

    def test_a_plan_that_already_reaches_it_is_unchanged(self):
        inputs = self._in((2, 30), 20.0, pv_kwh=2.0)          # a dull day buys well over 50%
        a = fs.plan(inputs)
        self.assertGreaterEqual(a.charge_cutoff_pct, 50.0)
        self.assertEqual(a.control_key(), self._minimum_off(inputs).control_key())

    def test_a_booked_free_hour_skips_the_minimum(self):
        inputs = self._in((2, 0), 21.7, free=((13, 15),))
        self.assertEqual(fs.plan(inputs).control_key(), self._minimum_off(inputs).control_key())
        self.assertNotIn("50% minimum", fs.plan(inputs).reason)

    def test_a_warning_fills_the_battery_to_the_ceiling_in_the_window(self):
        """5.133.0 (CliveS, 24-Oct-2026): any warning charges to the ceiling, whatever
        the day needs. Without one the charge still stops at the planned need."""
        plain = fs.plan(self._in((2, 0), 40.0))
        storm = fs.plan(self._in((2, 0), 40.0, storm_fill=True))
        self.assertEqual(storm.mode, fs.MODE_CHARGE)
        self.assertEqual(storm.charge_cutoff_pct, 100.0)
        self.assertLess(plain.charge_cutoff_pct, 100.0)

    def test_a_dull_day_fills_the_battery_on_a_normal_night(self):
        """5.140.1 (CliveS, 30-Oct-2026): the 95% limit is lifted. A day the sun will not
        fill can be charged to 100%, with no warning and nothing owed."""
        dull = fs.plan(self._in((2, 0), 40.0, pv_kwh=3.0))
        self.assertEqual(dull.mode, fs.MODE_CHARGE)
        self.assertEqual(dull.charge_cutoff_pct, 100.0)

    def test_a_bright_day_still_leaves_room_for_the_sun(self):
        """Lifting the limit must not turn the charge into a fill."""
        bright = fs.plan(self._in((2, 0), 40.0, pv_kwh=40.0))
        self.assertLess(bright.charge_cutoff_pct, 90.0)

    def test_a_booked_free_hour_still_keeps_its_room_on_a_dull_day(self):
        kept = fs.plan(self._in((2, 0), 40.0, pv_kwh=3.0, free=((12, 13),)))
        self.assertLess(kept.charge_cutoff_pct, 100.0)

    def test_a_warning_fill_is_a_no_op_when_already_full(self):
        storm = fs.plan(self._in((2, 0), 100.0, storm_fill=True))
        self.assertNotEqual(storm.mode, fs.MODE_CHARGE)

    def test_it_never_exceeds_the_site_ceiling(self):
        inputs = self._in((2, 0), 21.7, site=_site(max_charge_soc_pct=40.0))
        d = fs.plan(inputs)
        self.assertLessEqual(d.charge_cutoff_pct, 40.0)

    def test_only_the_cheap_window_reads_it(self):
        for hhmm, soc in (((11, 0), 30.0), ((16, 30), 60.0), ((20, 0), 30.0)):
            inputs = self._in(hhmm, soc)
            self.assertEqual(fs.plan(inputs).control_key(),
                             self._minimum_off(inputs).control_key(), hhmm)

    def test_once_there_the_charge_stops_asking(self):
        inputs = self._in((3, 30), 50.2)
        self.assertEqual(fs.plan(inputs).control_key(), self._minimum_off(inputs).control_key())


class TestADullDayFillsTheBattery(unittest.TestCase):
    """v2.19 (SigenEnergyManager 5.145.0). CliveS, 06-Nov-2026: "if the solar for the
    day is less than 10kw fill the battery full between 2-5am"."""

    DAY = datetime(2026, 11, 5, tzinfo=LONDON).date()

    def _in(self, hhmm, soc, pv_kwh, free=(), **over):
        commitments = tuple(_free(self.DAY, a, b) for a, b in free)
        kw = dict(pv=_pv(self.DAY, pv_kwh, first_hour=8, last_hour=16),
                  house=_profile(10.0), commitments=commitments)
        kw.update(over)
        return _inputs(hhmm, soc_pct=soc, day=(2026, 11, 5), **kw)

    def _rule_off(self, inputs):
        saved, fs.DULL_DAY_FILL_PV_KWH = fs.DULL_DAY_FILL_PV_KWH, 0.0
        try:
            return fs.plan(inputs)
        finally:
            fs.DULL_DAY_FILL_PV_KWH = saved

    def test_the_threshold_is_ten_kwh(self):
        self.assertEqual(fs.DULL_DAY_FILL_PV_KWH, 10.0)

    def test_a_dull_day_charges_to_full(self):
        inputs = self._in((2, 0), 25.0, 6.0)
        sized = self._rule_off(inputs)
        filled = fs.plan(inputs)
        self.assertEqual(sized.mode, fs.MODE_CHARGE)
        self.assertLess(sized.charge_cutoff_pct, 100.0)     # the sized need stops short
        self.assertEqual(filled.mode, fs.MODE_CHARGE)
        self.assertEqual(filled.charge_cutoff_pct, 100.0)
        self.assertGreater(filled.planned_kwh, sized.planned_kwh)
        self.assertIn("fills the battery because only about 6 kWh of sun", filled.reason)

    def test_the_reason_still_adds_up(self):
        d = fs.plan(self._in((2, 0), 25.0, 6.0))
        self.assertIn(f"buying about {d.planned_kwh:.1f} kWh", d.reason)

    def test_ten_kwh_or_more_is_left_to_the_sized_charge(self):
        for pv in (10.5, 14.0, 30.0):
            inputs = self._in((2, 0), 25.0, pv)
            self.assertEqual(fs.plan(inputs).control_key(),
                             self._rule_off(inputs).control_key(), pv)

    def test_it_reads_the_forecast_as_published_not_the_dimmed_one(self):
        # 11 kWh published is 8.8 kWh after CHARGE_PV_FACTOR; that is not a dull day.
        inputs = self._in((2, 0), 25.0, 11.0)
        self.assertFalse(fs.dull_day_fill(inputs, fs.next_local(inputs.now, LONDON,
                                                                fs.FLUX_CHARGE_END)))
        self.assertEqual(fs.plan(inputs).control_key(), self._rule_off(inputs).control_key())

    def test_a_booked_free_hour_keeps_its_room(self):
        inputs = self._in((2, 0), 25.0, 6.0, free=((12, 13),))
        d = fs.plan(inputs)
        self.assertLess(d.charge_cutoff_pct, 100.0)
        self.assertNotIn("fills the battery because", d.reason)

    def test_a_full_battery_buys_nothing(self):
        self.assertNotEqual(fs.plan(self._in((2, 0), 100.0, 6.0)).mode, fs.MODE_CHARGE)

    def test_it_never_exceeds_the_site_ceiling(self):
        d = fs.plan(self._in((2, 0), 25.0, 6.0, site=_site(max_charge_soc_pct=90.0)))
        self.assertLessEqual(d.charge_cutoff_pct, 90.0)

    def test_outside_the_cheap_window_nothing_changes(self):
        for hhmm, soc in (((11, 0), 60.0), ((16, 30), 80.0), ((20, 0), 40.0)):
            inputs = self._in(hhmm, soc, 6.0)
            self.assertEqual(fs.plan(inputs).control_key(),
                             self._rule_off(inputs).control_key(), hhmm)


class TestTheChargePlansOnADimmerDay(unittest.TestCase):
    """v2.7. CliveS, 29-Sep-2026: "yes set it to 80% all year". The 2am charge plans
    on CHARGE_PV_FACTOR of the solar forecast; nothing else in the planner does."""

    DAY = datetime(2026, 9, 29, tzinfo=LONDON).date()

    def _in(self, hhmm, soc, pv_kwh, **over):
        return _inputs(hhmm, soc_pct=soc, day=(2026, 9, 29),
                       pv=_pv(self.DAY, pv_kwh, first_hour=8, last_hour=18), **over)

    def test_the_factor_is_eighty_percent(self):
        self.assertEqual(fs.CHARGE_PV_FACTOR, 0.8)

    def test_the_charge_is_the_one_a_dimmer_forecast_would_make(self):
        a = self._in((2, 30), 60.0, 15.0)
        dim = self._in((2, 30), 60.0, 15.0)
        dim = fs.FluxInputs(**{**dim.__dict__, "pv": dim.pv.scaled(0.8)})
        saved = fs.CHARGE_PV_FACTOR
        try:
            got = fs.plan(a)
            fs.CHARGE_PV_FACTOR = 1.0
            want = fs.plan(dim)
        finally:
            fs.CHARGE_PV_FACTOR = saved
        self.assertEqual(got.control_key(), want.control_key())

    def test_the_29_september_night_buys_more_than_it_did(self):
        # 60% at 2am, about 15 kWh forecast: the day brought 11 and the sale ran
        # out at 17:46. Planned on 80% the charge goes higher.
        inputs = self._in((2, 0), 60.0, 15.0)
        saved = fs.CHARGE_PV_FACTOR
        try:
            new = fs.plan(inputs)
            fs.CHARGE_PV_FACTOR = 1.0
            old = fs.plan(inputs)
        finally:
            fs.CHARGE_PV_FACTOR = saved
        self.assertEqual(new.mode, fs.MODE_CHARGE)
        self.assertGreater(new.charge_cutoff_pct, old.charge_cutoff_pct
                           if old.mode == fs.MODE_CHARGE else 60.0)

    def test_nothing_outside_the_cheap_window_reads_the_factor(self):
        saved = fs.CHARGE_PV_FACTOR
        try:
            for hhmm, soc in (((16, 30), 90.0), ((11, 0), 50.0), ((20, 0), 60.0)):
                a = fs.plan(self._in(hhmm, soc, 15.0))
                fs.CHARGE_PV_FACTOR = 1.0
                b = fs.plan(self._in(hhmm, soc, 15.0))
                fs.CHARGE_PV_FACTOR = saved
                self.assertEqual(a.control_key(), b.control_key(), hhmm)
        finally:
            fs.CHARGE_PV_FACTOR = saved

    def test_a_bright_day_still_buys_little(self):
        d = fs.plan(self._in((2, 0), 40.0, 40.0))
        bought = d.planned_kwh if d.mode == fs.MODE_CHARGE else 0.0
        self.assertLess(bought, 6.0)


if __name__ == "__main__":
    unittest.main()
