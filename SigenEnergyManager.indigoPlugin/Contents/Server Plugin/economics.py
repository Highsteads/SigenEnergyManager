#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    economics.py
# Description: Whole-house cost settlement and the daily / yesterday / period / calendar
#              economics summaries. Lifted out of plugin.py, and Indigo-free by design.
# Author:      CliveS & Claude Opus 5
# Date:        02-10-2026
# Version:     1.2 (06-12-2026, Claude Fable 5.2, deep review batch H: a day with no
#              import price keeps its export income and standing charge in the
#              week, month and year totals, its import cost shown as unknown and
#              the total marked incomplete; a day with an energy figure nobody
#              read is treated the same and is not settled; today's card is not
#              built on a figure with no reading. One _aggregate_days for both
#              summaries.)
#              1.1 (review 02-10-2026: settle gate measured against the real day length)

"""Money, worked out from the daily history.

Everything here reads `daily_history.json` and the Octopus ledger and returns numbers. It
touches no Indigo API and imports nothing from `plugin`, which is what keeps it testable
without a server and keeps the import graph one-way — `plugin` imports this, never the
reverse.

The clock is injected rather than read. Four of these derive week, month and year cutoffs
from "now", so a caller pinning the clock is the only way to test them without the answers
changing daily and breaking outright at a month boundary.

Written for a plugin that drives a real battery: every method has to survive a history file
that is sparse, partly settled, or absent altogether. Rows gain fields over time, and at the
time of writing 82 of 152 real rows carried settled costs and only 65 carried standing
rates, so an absent field is the normal case rather than an edge one.
"""

import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone   # noqa: F401  (used by moved code)

import london_time

DEFAULT_EXPORT_RATE_P = 12.0

# kWh that reach the battery for each kWh bought to charge it. Measured here
# from 851 half-hour records, 5 to 22 December 2026: 0.947 fitted over all of
# them, 0.949 over the night charges alone. A kWh in the battery is therefore
# worth the cheapest import price divided by this.
CHARGE_STORED_SHARE = 0.948


def _atomic_write_json(path, data, indent=2):
    """Write JSON atomically: serialise to a sibling temp file, fsync, then
    os.replace() over the target.  A crash mid-write can never truncate the
    destination (matters for the never-pruned daily_history.json)."""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=indent)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ONE LOCK FOR daily_history.json (review 06-12-2026, findings 2 and 61).
#
# Four writers each read the whole file, changed it in memory and wrote the whole
# list back: the midnight append and the cost settle on the tick thread, and the
# re-pricing and the grid-only backfill on the Octopus worker (or on Indigo's
# thread, from a menu refresh). Nothing serialised them. The atomic replace
# stopped a torn file but not a lost update: a worker that read before the
# midnight append and wrote after it removed the day just ended, for good.
#
# The rules every writer follows:
#   * the lock is held only to re-read the file, change it and write it back,
#     never across a network call or a long calculation;
#   * the change is worked out beforehand and applied BY DATE to the list read
#     inside the lock, so a row another writer added or changed in between is
#     kept;
#   * the plugin's _state_lock may be held when this lock is taken (the midnight
#     task does), and is NEVER taken while this one is held.
#
# Re-entrant, and module-level: every Plugin and every Economics object in one
# process writes the same file.
DAILY_HISTORY_LOCK = threading.RLock()


def update_daily_history(path, apply, write=None):
    """Change daily_history.json under DAILY_HISTORY_LOCK.

    Reads the file afresh, hands the list to `apply(records)`, and writes the
    list back when apply returns a true value. Returns what apply returned, or
    None when the file is missing or is not a JSON list (nothing is written).
    A write that fails raises to the caller, which has its own words for it.
    `write` is the caller's own atomic writer; the default is this module's.
    """
    with DAILY_HISTORY_LOCK:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                records = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(records, list):
            return None
        changed = apply(records)
        if changed:
            (write or _atomic_write_json)(path, records)
        return changed


class Economics:
    """Cost settlement and the economics summaries, over a daily-history file.

    Constructed with what it needs rather than reaching for it: the data directory,
    the Octopus client, a logger, and a callable returning the current London-aware
    datetime. The default clock is `london_time.london_now`; the plugin passes a
    late-bound lambda so its own `_london_now` stays the single source of "now".
    """

    COST_SETTLE_WINDOW_DAYS = 14   # settle whole-house cost for the last N days
    # At most this many days are asked of Octopus in one settle cycle (review
    # 06-12-2026, finding 8). The settle runs on the plugin's 10-second tick, and
    # each day costs up to two requests of up to 15 s: fourteen days in one pass
    # could hold the Modbus poll and the Flux supervisor for minutes. Two days is
    # at most four requests a cycle; the days not asked this time go first next
    # time, so a backlog still clears, two days every six hours.
    COST_SETTLE_MAX_DAYS_PER_CYCLE = 2
    COST_SETTLE_MIN_SLOTS   = 46   # require a (near-)complete electricity day (of 48)
    COST_SETTLE_MAX_MISSING = 2    # ...i.e. at most 2 half-hours short of the real day
    # A day Octopus has still not completed after this long is settled with the
    # missing half hours taken from the plugin's own record.
    COST_FILL_AFTER_DAYS  = 7
    COST_FILL_MIN_SLOTS   = 40
    COST_OLD_DAYS         = 120    # how far back an unsettled day is still looked at
    COST_SAY_AFTER_DAYS   = 3      # a day this old and still unsettled says why

    def __init__(self, data_dir, octopus=None, logger=None, now_fn=None,
                 price_readings=None, export_day=None):
        # price_readings(side, date, [(start, end, kWh)]) -> pence a kWh or None;
        # export_day(date) -> Octopus's export readings for the day, or None.
        # Both come from the plugin, which knows the tariff. None: not done.
        self._price_readings = price_readings
        self._export_day     = export_day
        self.data_dir  = data_dir
        self.octopus   = octopus
        self.logger    = logger or logging.getLogger("SigenEnergyManager.Economics")
        self._now_fn   = now_fn or london_time.london_now
        # Cache for the parsed history, invalidated on mtime. Moved with the code
        # that uses it; it was two attributes on the plugin before.
        self._wh_hist_cache = None
        self._wh_hist_mtime = None

    # ---- clock ------------------------------------------------------------
    @classmethod
    def _settle_min_slots(cls, date_str):
        """Half-hours needed before a local day may settle: its real slot count less
        COST_SETTLE_MAX_MISSING. 46 on a normal day, 44 on the 23-hour clocks-forward
        day, 48 on the 25-hour clocks-back day. Falls back to COST_SETTLE_MIN_SLOTS
        when the day length cannot be worked out (no tz database, bad date)."""
        try:
            d = datetime.strptime(date_str, "%Y-%m-%d")
            start = london_time.london_localise(d)
            end   = london_time.london_localise(d + timedelta(days=1))
            if start is None or end is None:
                return cls.COST_SETTLE_MIN_SLOTS
            n = int((end.astimezone(timezone.utc) - start.astimezone(timezone.utc))
                    .total_seconds() // 1800)
        except (TypeError, ValueError):
            return cls.COST_SETTLE_MIN_SLOTS
        if n <= cls.COST_SETTLE_MAX_MISSING:
            return cls.COST_SETTLE_MIN_SLOTS
        return n - cls.COST_SETTLE_MAX_MISSING

    def _now(self):
        """Current time as an aware Europe/London datetime."""
        return self._now_fn()

    def _today(self):
        """Today's date in Europe/London."""
        return self._now_fn().date()

    # ---- moved verbatim from plugin.Plugin --------------------------------

    @staticmethod
    def _row_grid_only_rate_p(rec, import_rate_p):
        """What a kWh would have cost on a day with no solar or battery, for one
        history row: the row's own grid_only_rate_p where the day recorded one
        (5.148.0), else the day's import rate, which is what every day used
        before."""
        try:
            g = float(rec.get("grid_only_rate_p") or 0.0)
        except (TypeError, ValueError, AttributeError):
            g = 0.0
        return g if g > 0 else import_rate_p

    @staticmethod
    def _pence(gbp):
        """Pounds as whole pence. Every total is added up from these, so that the
        figures on show always make the total beside them."""
        return int(round(round(float(gbp or 0.0), 2) * 100))

    @staticmethod
    def _compute_daily_economics(home_kwh, import_kwh, export_kwh,
                                 import_rate_p, export_rate_p,
                                 grid_only_rate_p=None):
        """Return the economics dict for a single day's energy figures.

        All four kWh values are non-negative floats.  import_rate_p and
        export_rate_p are pence per kWh (positive).  Either rate being None
        produces a None-result dict so the caller can render "—".

        grid_only_rate_p (5.148.0): what the house's own use would have cost a
        kWh with no solar and no battery, the day's home use weighed by the
        price in force in each half hour. On a banded tariff this is not the
        import rate: the import rate is weighed by when the BATTERY bought,
        which on Flux is nearly all in the cheap three hours, so pricing the
        whole house at it said a grid-only day would have cost about half
        what it would. None means there is no such figure (a flat tariff, or
        a day that could not be weighed) and the import rate is used, as before.
        """
        if import_rate_p is None or export_rate_p is None:
            return {
                "import_rate_p":      import_rate_p,
                "export_rate_p":      export_rate_p,
                "grid_only_rate_p":   None,
                "import_cost_gbp":    None,
                "export_revenue_gbp": None,
                "no_solar_cost_gbp":  None,
                "net_today_gbp":      None,
                "solar_benefit_gbp":  None,
            }
        try:
            grid_only_p = float(grid_only_rate_p) if grid_only_rate_p is not None else 0.0
        except (TypeError, ValueError):
            grid_only_p = 0.0
        if not grid_only_p > 0:
            grid_only_p = float(import_rate_p)
        import_cost_p   = import_kwh * import_rate_p
        export_rev_p    = export_kwh * export_rate_p
        no_solar_cost_p = home_kwh   * grid_only_p
        def _gbp(p):
            return round(p / 100.0, 2)
        cost, earned, grid_only_cost = (
            Economics._pence(_gbp(v)) for v in (import_cost_p, export_rev_p, no_solar_cost_p))
        net_p           = earned - cost
        benefit_p       = grid_only_cost - cost + earned
        return {
            "import_rate_p":      round(float(import_rate_p), 2),
            "export_rate_p":      round(float(export_rate_p), 2),
            "grid_only_rate_p":   round(float(grid_only_p), 2),
            "import_cost_gbp":    _gbp(import_cost_p),
            "export_revenue_gbp": _gbp(export_rev_p),
            "no_solar_cost_gbp":  _gbp(no_solar_cost_p),
            "net_today_gbp":      _gbp(net_p),
            "solar_benefit_gbp":  _gbp(benefit_p),
        }

    # What one day publishes about its battery, and saves in its history row.
    BATTERY_CHANGE_KEYS = ("battery_change_kwh", "battery_change_gbp",
                           "battery_change_rate_p")

    @staticmethod
    def battery_change(start_pct, end_pct, capacity_kwh, cheapest_p):
        """What the battery gained or lost between two levels, and what that is worth.

        Returns the three published fields, each None when it is not known.
        The kWh and the pounds are signed: negative when the battery ended
        lower than it started. The rate is pence for each stored kWh.
        """
        def _num(value):
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            return number if number - number == 0.0 else None
        start, end = _num(start_pct), _num(end_pct)
        capacity, cheapest = _num(capacity_kwh), _num(cheapest_p)
        out = dict.fromkeys(Economics.BATTERY_CHANGE_KEYS)
        rate_p = None
        if cheapest is not None and cheapest >= 0:
            rate_p = cheapest / CHARGE_STORED_SHARE
            out["battery_change_rate_p"] = round(rate_p, 2)
        if start is not None and end is not None and capacity is not None and capacity > 0:
            kwh = (end - start) / 100.0 * capacity
            out["battery_change_kwh"] = round(kwh, 2)
            if rate_p is not None:
                out["battery_change_gbp"] = round(kwh * rate_p / 100.0, 2)
        return out

    @staticmethod
    def with_battery(card, change, money_partial=False):
        """One day's card with the change in the battery counted in its benefit.

        The sum without the battery is kept as benefit_without_battery_gbp. The
        benefit is unknown when the change is unknown, and when the money only
        covers part of the day (the change is for the whole of it).
        """
        without = card.get("solar_benefit_gbp")
        card["benefit_without_battery_gbp"] = without
        for key in Economics.BATTERY_CHANGE_KEYS:
            card[key] = change.get(key)
        gbp = card["battery_change_gbp"]
        card["solar_benefit_gbp"] = (None if without is None or gbp is None or money_partial
                                     else round(without + gbp, 2))
        return card

    @staticmethod
    def _row_standing_p(rec, fallback_p):
        """Electricity standing charge in pence for one history row.

        Prefers the value frozen on the day; falls back to the current ledger;
        returns 0.0 when neither is known so a missing rate can only ever
        understate, never invent a charge.
        """
        v = rec.get("elec_standing_p_day")
        try:
            if v is not None:
                return float(v)
        except (TypeError, ValueError):
            pass
        try:
            return float(fallback_p) if fallback_p is not None else 0.0
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _wh_build_card(import_kwh, export_kwh, elec_unit_p, export_rate_p,
                       elec_standing_p, gas_kwh, gas_unit_p, gas_standing_p,
                       provisional, gas_estimated):
        """Assemble a whole-house card dict from kWh + rates (None-safe).

        When the electricity unit rate is unknown but import is non-zero the
        bill cannot be known either, so bill/net/covered come back None and the
        page renders "—". Returning 0.00 for the unit cost — as this did — left
        the standing charge as the whole bill, which nearly always beat the
        export revenue and painted a green "Covered" badge over a bill nobody
        had actually worked out.
        """
        rate_missing = (elec_unit_p is None and (import_kwh or 0.0) > 0.0)
        eu = (import_kwh * elec_unit_p / 100.0) if (import_kwh is not None and elec_unit_p is not None) else 0.0
        es = (elec_standing_p / 100.0) if elec_standing_p is not None else 0.0
        gu = (gas_kwh * gas_unit_p / 100.0) if (gas_kwh is not None and gas_unit_p is not None) else 0.0
        gs = (gas_standing_p / 100.0) if gas_standing_p is not None else 0.0
        eu_p, es_p, gu_p, gs_p = (Economics._pence(v) for v in (eu, es, gu, gs))
        bill_p = eu_p + es_p + gu_p + gs_p
        # `is None` not truthiness — a genuine 0p export rate is a real rate,
        # and the old test silently swapped it for 12p.
        er   = export_rate_p if export_rate_p is not None else DEFAULT_EXPORT_RATE_P
        exp_p = Economics._pence((export_kwh or 0.0) * er / 100.0)
        return {
            # The kWh these costs were computed FROM, carried alongside them so
            # a consumer cannot pair a live cost with a stale volume.
            "import_kwh":            import_kwh,
            "export_kwh":            export_kwh,
            "gas_kwh":               gas_kwh,
            "electric_unit_gbp":     None if rate_missing else eu_p / 100,
            "electric_standing_gbp": es_p / 100,
            "electric_gbp":          None if rate_missing else (eu_p + es_p) / 100,
            "gas_unit_gbp":          gu_p / 100,
            "gas_standing_gbp":      gs_p / 100,
            "gas_gbp":               (gu_p + gs_p) / 100,
            "bill_gbp":              None if rate_missing else bill_p / 100,
            "export_gbp":            exp_p / 100,
            "net_gbp":               None if rate_missing else (exp_p - bill_p) / 100,
            "covered":               None if rate_missing else exp_p >= bill_p,
            "rate_missing":          rate_missing,
            "provisional":           provisional,
            "gas_estimated":         gas_estimated,
        }

    @staticmethod
    def _free_credit_gbp(rec):
        """The free-hour money Octopus paid back for this day, or 0.0."""
        try:
            return float(rec.get("free_credit_gbp") or 0.0)
        except (TypeError, ValueError, AttributeError):
            return 0.0

    @staticmethod
    def _with_free(export_gbp, bill_gbp, free_gbp):
        """The card fields a free-hour credit changes. {} where there is none."""
        if not free_gbp:
            return {}
        out = {"free_gbp": round(free_gbp, 2)}
        if export_gbp is not None and bill_gbp is not None:
            net = round(float(export_gbp) - float(bill_gbp) + free_gbp, 2)
            out.update(net_gbp=net, covered=net >= 0)
        return out

    @staticmethod
    def _wh_card_from_row(rec):
        """Build the whole-house card dict from a cost-settled daily_history row."""
        if not rec or not rec.get("cost_settled"):
            return None
        eu = rec.get("elec_unit_cost_gbp") or 0.0
        free = Economics._free_credit_gbp(rec)
        es = rec.get("elec_standing_gbp")  or 0.0
        gu = rec.get("gas_unit_cost_gbp")  or 0.0
        gs = rec.get("gas_standing_gbp")   or 0.0
        eu_p, es_p, gu_p, gs_p = (Economics._pence(v) for v in (eu, es, gu, gs))
        bill = (eu_p + es_p + gu_p + gs_p) / 100
        if all(rec.get(k) is None for k in ("elec_unit_cost_gbp", "elec_standing_gbp",
                                            "gas_unit_cost_gbp", "gas_standing_gbp")):
            bill = rec.get("whole_house_bill_gbp")    # no parts to add up: unknown stays so
        export = rec.get("export_revenue_gbp")
        if export is None or bill is None:
            net, covered = None, rec.get("covered")
        else:
            net = (Economics._pence(export) - Economics._pence(bill)) / 100
            covered = net >= 0
        return {
            # The kWh the settle step actually PRICED — import_kwh_octo, not
            # grid_import_kwh.  Publishing any other figure beside these costs
            # would let the two contradict each other, which is the whole
            # reason the kWh are carried on the card at all.
            "import_kwh":            rec.get("import_kwh_octo"),
            "export_kwh":            rec.get("grid_export_kwh"),
            "gas_kwh":               rec.get("gas_kwh"),
            "electric_unit_gbp":     eu_p / 100,
            "electric_standing_gbp": es_p / 100,
            "electric_gbp":          (eu_p + es_p) / 100,
            "gas_unit_gbp":          gu_p / 100,
            "gas_standing_gbp":      gs_p / 100,
            "gas_gbp":               (gu_p + gs_p) / 100,
            "bill_gbp":              bill,
            "export_gbp":            export,
            "net_gbp":               net,
            "covered":               covered,
            **Economics._with_free(export, bill, free),
            "provisional":           False,
            "gas_estimated":         False,
        }

    @staticmethod
    def _banded_day_without_a_price(rec):
        """True for a day on a banded tariff that was recorded with no import
        price: its imports could not be weighed by band (no half-hour record)
        and nothing stood in for them, so the row says "estimated" and carries
        no rate. The ledger's unit rate is only the band in force when the
        ledger was read, so it cannot price that whole day; the price is
        unknown until the plugin weighs the day (_reprice_provisional_days)."""
        if not isinstance(rec, dict) or rec.get("import_rate_basis") != "estimated":
            return False
        try:
            float(rec.get("rate_today_p"))
        except (TypeError, ValueError):
            return True
        return False

    @staticmethod
    def _wh_provisional_from_row(rec, elec_standing_p, gas_unit_p,
                                 gas_standing_p, gas_est_kwh, fin_elec_unit_p,
                                 has_gas=True):
        """Provisional card for a not-yet-settled recent day, from the row's
        Sigen-measured import/export (complete at midnight) plus an estimated gas
        figure.  Electric and export are accurate; only gas is an estimate until
        Octopus settles the day, at which point the settled row takes over."""
        def _f(v, d=None):
            try:
                return float(v) if v is not None else d
            except (TypeError, ValueError):
                return d
        imp_kwh       = _f(rec.get("grid_import_kwh"), 0.0)
        exp_kwh       = _f(rec.get("grid_export_kwh"), 0.0)
        # A banded day with no price of its own is shown as unknown, not at
        # whichever band the ledger happened to be read in.
        if Economics._banded_day_without_a_price(rec):
            fin_elec_unit_p = None
        elec_unit_p   = _f(rec.get("rate_today_p"), fin_elec_unit_p)
        export_rate_p = _f(rec.get("export_rate_p"), DEFAULT_EXPORT_RATE_P)
        es_p          = _f(rec.get("elec_standing_p_day"), elec_standing_p)
        gu_p          = _f(rec.get("gas_unit_p_day"), gas_unit_p)
        gs_p          = _f(rec.get("gas_standing_p_day"), gas_standing_p)
        card = Economics._wh_build_card(imp_kwh, exp_kwh, elec_unit_p, export_rate_p,
                                        es_p, gas_est_kwh, gu_p, gs_p,
                                        provisional=True,
                                        gas_estimated=(gas_est_kwh is not None and has_gas))
        card.update(Economics._with_free(card["export_gbp"], card["bill_gbp"],
                                         Economics._free_credit_gbp(rec)))
        return card

    def _fill_missing_halfhours(self, date_str, readings, column):
        """(readings with the missing half hours added from the plugin's own
        record, how many), or None unless that record covers every one of them.
        `column` is grid_import_kwh or grid_export_kwh, never from input."""
        try:
            d = datetime.strptime(date_str, "%Y-%m-%d")
            start = london_time.london_localise(d).astimezone(timezone.utc)
            end   = london_time.london_localise(d + timedelta(days=1)).astimezone(timezone.utc)
        except (AttributeError, TypeError, ValueError):
            return None
        have = {a for a, _b, _v in readings or []}
        missing = []
        at = start
        while at < end:
            if at not in have:
                missing.append((at, at + timedelta(minutes=30)))
            at += timedelta(minutes=30)
        if not missing:
            return list(readings), 0
        con = None
        try:
            con = sqlite3.connect(os.path.join(self.data_dir, "energy_timeseries.db"),
                                  timeout=5.0)
            # From the evening before: a row can begin before midnight.
            rows = con.execute(
                f"SELECT slot_start, slot_end, {column} FROM halfhourly "
                f"WHERE slot_start >= ? AND slot_start < ?",
                ((d - timedelta(days=1)).strftime("%Y-%m-%dT00:00:00"),
                 (d + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00"))).fetchall()
        except sqlite3.Error as exc:
            self.logger.debug(f"[CostSettle] own record for {date_str}: {exc}")
            return None
        finally:
            if con is not None:
                con.close()
        own = []
        for a, b, kwh in rows:
            try:
                a, b = (london_time.london_localise(
                    datetime.strptime(str(x), "%Y-%m-%dT%H:%M:%S")).astimezone(timezone.utc)
                        for x in (a, b))
                if b > a:
                    own.append((a, b, float(kwh)))
            except (AttributeError, TypeError, ValueError):
                continue
        out = list(readings or [])
        for a, b in missing:
            covered = kwh = 0.0
            for x, y, value in own:
                overlap = (min(b, y) - max(a, x)).total_seconds()
                if overlap > 0:
                    covered += overlap
                    kwh     += value * overlap / (y - x).total_seconds()
            if covered < (b - a).total_seconds() - 5:
                return None
            out.append((a, b, kwh))
        return sorted(out), len(missing)

    def _day_slot_count(self, date_str):
        """The half hours in a local day: 48, 46 or 50."""
        return self._settle_min_slots(date_str) + self.COST_SETTLE_MAX_MISSING

    def _metered_fields(self, date_str, import_readings):
        """The day's two rates from Octopus's own half hours, each at its own
        price: {} where that cannot be done, and the export pair only when the
        export readings are all in. The kWh the money is worked on do not change."""
        out = {}
        if self._price_readings is None:
            return out
        rate = self._price_readings("import", date_str, import_readings)
        if rate is not None:
            out.update(rate_today_p=rate, import_rate_basis="metered")
        try:
            export = self._export_day(date_str) if self._export_day else None
        except Exception as exc:                            # noqa: BLE001
            self.logger.debug(f"[CostSettle] export readings for {date_str}: {exc!r}")
            export = None
        readings = None
        if export and export.get("readings"):
            if (export.get("complete") is not False
                    and export.get("slots", 0) >= self._settle_min_slots(date_str)):
                readings = export["readings"]
            elif self._age_days(date_str) >= self.COST_FILL_AFTER_DAYS \
                    and export.get("slots", 0) >= self.COST_FILL_MIN_SLOTS:
                filled = self._fill_missing_halfhours(date_str, export["readings"],
                                                      "grid_export_kwh")
                readings = filled[0] if filled else None
        if readings:
            rate = self._price_readings("export", date_str, readings)
            if rate is not None:
                out.update(export_rate_p=rate, export_rate_basis="metered")
        return out

    def _age_days(self, date_str):
        try:
            return (self._today() - datetime.strptime(date_str, "%Y-%m-%d").date()).days
        except (TypeError, ValueError):
            return 0

    def _metered_fields_for_settled(self, date_str, rec):
        """_metered_fields for a day already settled: its import readings are
        asked for again, and must be all in."""
        imp = self.octopus.get_import_kwh_for_date(date_str)
        if not imp:
            return {}
        readings = imp.get("readings")
        if (imp.get("complete") is False
                or imp.get("slots", 0) < self._settle_min_slots(date_str)):
            # Only a day that was settled with half hours of our own.
            if not rec.get("cost_filled_halfhours"):
                return {}
            filled = self._fill_missing_halfhours(date_str, readings, "grid_import_kwh")
            if not filled:
                return {}
            readings = filled[0]
        return self._metered_fields(date_str, readings)

    def _current_elec_standing_p(self):
        """Today's electricity standing charge in pence/day, or None.

        Used as the fallback for history rows written before per-day rate
        capture (elec_standing_p_day), which is 87 of the first 121 rows here.
        Mirrors the _day_rate fallback in _settle_whole_house_costs.
        """
        try:
            fin = self.octopus.get_account_financials() if self.octopus else None
        except Exception:
            return None
        if not fin or not fin.get("elec"):
            return None
        try:
            v = fin["elec"].get("standing_p")
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    def _yesterday_economics(self, export_rate_p, fallback_import_rate_p, finish=None):
        """Read yesterday's totals from daily_history.json and compute economics.

        Returns (economics_dict, date_str) or (None-econ-dict, "").
        Uses the rate_today_p recorded in yesterday's history entry. A day with
        no price of its own is unknown: today's price is never used for it
        (fallback_import_rate_p is accepted and not used).

        `finish(card, row)`, when given, completes the card from the history row
        it was built from.
        """
        path = os.path.join(self.data_dir, "daily_history.json")
        if not os.path.exists(path):
            return self._compute_daily_economics(0, 0, 0, None, None), ""
        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except (OSError, ValueError):
            return self._compute_daily_economics(0, 0, 0, None, None), ""
        if not records:
            return self._compute_daily_economics(0, 0, 0, None, None), ""
        # Look up YESTERDAY by date, not records[-1] — after a missed-midnight restart
        # (Mac asleep over midnight) the last row may be the day before, mislabelling
        # the "yesterday" card. Fall back to the most recent row if the date is absent.
        today_local = self._today()
        y_str   = (today_local - timedelta(days=1)).strftime("%Y-%m-%d")
        by_date = {r.get("date"): r for r in records if r.get("date")}
        yest = by_date.get(y_str) or records[-1]
        date_str = yest.get("date", "")
        rate_p   = None
        try:
            r = float(yest.get("rate_today_p") or 0.0)
            if r > 0:
                rate_p = r
        except (TypeError, ValueError):
            pass
        unpriced = rate_p is None
        # Use yesterday's own saved export rate if present (v5.7+);
        # fall back to today's live export rate for older records.
        yest_export_p = export_rate_p
        try:
            er = float(yest.get("export_rate_p") or 0.0)
            if er > 0:
                yest_export_p = er
        except (TypeError, ValueError):
            pass
        if unpriced:
            # A day recorded with no import price is NOT valued at the rate in
            # force now. Its import cost and everything worked out from
            # it stay unknown; the export income, which is known, is shown.
            card = self._compute_daily_economics(0, 0, 0, None, yest_export_p)
            try:
                if yest_export_p is not None:
                    card["export_revenue_gbp"] = round(
                        float(yest.get("grid_export_kwh", 0.0) or 0.0)
                        * float(yest_export_p) / 100.0, 2)
            except (TypeError, ValueError):
                pass
            card["import_price_unknown"] = True
            if self._free_credit_gbp(yest):
                card["free_gbp"] = self._free_credit_gbp(yest)
            return (finish(card, yest) if finish else card), date_str
        card = self._compute_daily_economics(
            home_kwh      = float(yest.get("home_kwh",       0.0) or 0.0),
            import_kwh    = float(yest.get("grid_import_kwh", 0.0) or 0.0),
            export_kwh    = float(yest.get("grid_export_kwh", 0.0) or 0.0),
            import_rate_p = rate_p,
            export_rate_p = yest_export_p,
            grid_only_rate_p = (self._row_grid_only_rate_p(yest, rate_p)
                                if rate_p is not None else None),
        )
        free = self._free_credit_gbp(yest)
        if free:
            card["free_gbp"] = free
            for key in ("net_today_gbp", "solar_benefit_gbp"):
                if card.get(key) is not None:
                    card[key] = round(card[key] + free, 2)
        return (finish(card, yest) if finish else card), date_str

    def _whole_house_summary(self, import_rate_p, export_rate_p,
                             today_import_kwh=0.0, today_export_kwh=0.0):
        """Whole-house cost block for /api/status.

        Returns today (provisional), yesterday (settled where available),
        month-to-date net, days self-funded, account balance and the 30-day
        bill-vs-export series.  Fields are None when data isn't available yet.
        """
        out = {
            "today": None, "yesterday": None, "yesterday_date": "",
            "day_before": None, "day_before_date": "",
            "month": None, "self_funded": None, "balance_gbp": None,
            "series30": [],
        }
        try:
            fin = self.octopus.get_account_financials() if self.octopus else None
        except Exception:
            fin = None

        elec_standing_p = gas_unit_p = gas_standing_p = None
        fin_elec_unit_p = None
        if fin:
            out["balance_gbp"] = fin.get("balance_gbp")
            if fin.get("elec"):
                elec_standing_p = fin["elec"].get("standing_p")
                fin_elec_unit_p = fin["elec"].get("unit_p")
            if fin.get("gas"):
                gas_unit_p     = fin["gas"].get("unit_p")
                gas_standing_p = fin["gas"].get("standing_p")

        # /api/status hits this every ~5s but daily_history.json only changes at
        # midnight / on a settle, so cache the parse keyed by the file's mtime.
        path = os.path.join(self.data_dir, "daily_history.json")
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
        if (getattr(self, "_wh_hist_mtime", None) == mtime
                and getattr(self, "_wh_hist_cache", None) is not None):
            records = self._wh_hist_cache
        else:
            records = []
            try:
                with open(path, "r", encoding="utf-8") as f:
                    records = json.load(f)
            except (OSError, ValueError):
                records = []
            self._wh_hist_cache = records
            self._wh_hist_mtime = mtime
        by_date  = {r.get("date"): r for r in records if r.get("date")}
        settled  = [r for r in records if r.get("cost_settled")]

        now_local  = self._now()
        today      = now_local.date()
        month_pref = today.strftime("%Y-%m")

        # ---- Gas estimate: most recent settled gas_kwh within the last 7 days,
        # used for any day whose gas hasn't settled yet (today + recent days). ----
        gas_est_kwh = None
        gas_cutoff = (today - timedelta(days=7)).strftime("%Y-%m-%d")
        for r in sorted(settled, key=lambda x: x.get("date", ""), reverse=True):
            if r.get("date", "") < gas_cutoff:
                break
            if r.get("gas_kwh") is not None:
                try:
                    gas_est_kwh = float(r["gas_kwh"])
                    break
                except (TypeError, ValueError):
                    continue

        # Resolved before _day_card so the yesterday / day-before cards apply the
        # same gas test the today card does — without it an electricity-only user
        # got an "(est)" tag on a £0.00 gas line.
        has_gas = bool(self.octopus and self.octopus.gas_mprn and self.octopus.gas_serial)

        def _day_card(date_str):
            """Settled row if frozen, else a provisional card from the row's
            Sigen-measured import/export (complete at midnight) + estimated gas —
            so yesterday shows accurate electric + export while gas still settles."""
            rec = by_date.get(date_str)
            settled_card = self._wh_card_from_row(rec)
            if settled_card:
                return settled_card
            if rec is None:
                return None
            # No unit price is passed in: a past day is priced from its own row.
            return self._wh_provisional_from_row(
                rec, elec_standing_p, gas_unit_p, gas_standing_p,
                gas_est_kwh, None, has_gas=has_gas)

        # A meter that reads in m3 is turned into kWh by one set factor, and
        # Octopus bills from one that changes a little each month.
        about_gas = has_gas and getattr(self.octopus, "gas_unit", None) == "m3"

        # ---- Yesterday + day before ----
        y_str = (today - timedelta(days=1)).strftime("%Y-%m-%d")
        out["yesterday_date"] = y_str
        out["yesterday"]      = _day_card(y_str)
        d2_str = (today - timedelta(days=2)).strftime("%Y-%m-%d")
        out["day_before_date"] = d2_str
        out["day_before"]      = _day_card(d2_str)

        # ---- Today (provisional, from live Sigen totals) ----
        # Gas rates are only required when a gas meter exists — an electricity-only
        # user still gets a today card (the None-safe card treats gas cost as 0).
        has_gas = bool(self.octopus and self.octopus.gas_mprn and self.octopus.gas_serial)
        elec_unit_p_today = import_rate_p if import_rate_p is not None else fin_elec_unit_p
        if elec_standing_p is not None and (not has_gas or
                (gas_standing_p is not None and gas_unit_p is not None)):
            # Batch H, point 9: None means today's figure has had no reading
            # since midnight. No card is built from it: a bill worked out on 0
            # kWh would be believed. (0.0 itself is a real figure.)
            try:
                imp_kwh = None if today_import_kwh is None else float(today_import_kwh)
                exp_kwh = None if today_export_kwh is None else float(today_export_kwh)
            except (TypeError, ValueError):
                imp_kwh = exp_kwh = None
            if imp_kwh is not None and exp_kwh is not None:
                out["today"] = self._wh_build_card(
                    imp_kwh, exp_kwh, elec_unit_p_today, export_rate_p,
                    elec_standing_p, gas_est_kwh, gas_unit_p, gas_standing_p,
                    provisional=True, gas_estimated=(gas_est_kwh is not None and has_gas))

        if about_gas:
            for key in ("yesterday", "day_before", "today"):
                # a standing charge alone turns no m3 into kWh
                if out.get(key) and (out[key].get("gas_unit_gbp") or 0) > 0:
                    out[key]["gas_estimated_factor"] = True

        # ---- Month to date (settled rows this month) ----
        m_rows = [r for r in settled if (r.get("month") == month_pref
                                         or str(r.get("date", "")).startswith(month_pref))]
        if m_rows:
            cards    = [self._wh_card_from_row(r) for r in m_rows]
            bill_sum = sum(float(c["bill_gbp"] or 0.0) for c in cards)
            exp_sum  = sum(float(c["export_gbp"] or 0.0) for c in cards)
            free_sum = sum(c.get("free_gbp") or 0.0 for c in cards)
            covered_days = sum(1 for c in cards if c["covered"])
            def _kwh_sum(key):
                total = 0.0
                for r in m_rows:
                    try:
                        total += float(r.get(key) or 0.0)
                    except (TypeError, ValueError):
                        continue
                return round(total, 3)

            out["month"] = {
                "bill_gbp":   round(bill_sum, 2),
                "export_gbp": round(exp_sum, 2),
                "net_gbp":    round(exp_sum - bill_sum + free_sum, 2),
                "in_credit":  bool(round(exp_sum - bill_sum + free_sum, 2) >= 0),
                "days":       len(m_rows),
                # Same rows, same keys the settle step priced — so the month's
                # kWh and its £ are always the same set of days.
                "import_kwh": _kwh_sum("import_kwh_octo"),
                "export_kwh": _kwh_sum("grid_export_kwh"),
                "gas_kwh":    _kwh_sum("gas_kwh"),
            }
            if free_sum:
                out["month"]["free_gbp"] = round(free_sum, 2)
            out["self_funded"] = {
                "covered_days": covered_days,
                "settled_days": len(m_rows),
            }

        # ---- 30-day bill-vs-export series ----
        recent = sorted(settled, key=lambda x: x.get("date", ""))[-30:]
        for r in recent:
            card = self._wh_card_from_row(r)
            day = {"date":   r.get("date"),
                   "bill":   round(float(card["bill_gbp"] or 0.0), 2),
                   "export": round(float(card["export_gbp"] or 0.0), 2)}
            if card.get("free_gbp"):
                day["free"] = card["free_gbp"]
            out["series30"].append(day)
        return out

    #: What a window of days with nothing priced in it reports. One shape always,
    #: so a reader never has to ask whether a key is there.
    _NO_DAYS = {
        "days": 0,
        "import_total_gbp":   None, "export_total_gbp":   None,
        "no_solar_total_gbp": None, "net_total_gbp":      None,
        "benefit_total_gbp":  None,
        "elec_whole_house_total_gbp": None,
        "elec_whole_house_avg_gbp":   None,
        "import_avg_gbp":     None, "export_avg_gbp":     None,
        "no_solar_avg_gbp":   None, "net_avg_gbp":        None,
        "benefit_avg_gbp":    None,
        "standing_total_gbp": None,
        "free_total_gbp": None,
        "import_unknown_days": 0, "import_unknown_kwh": 0.0,
        "incomplete": False,
    }

    def _aggregate_days(self, subset, export_rate_p, fallback_import_rate_p,
                        fallback_standing_p):
        """Totals and daily averages over a set of history rows.

        Shared by the week / month / year summary and the calendar months (they
        were two copies of the same sums until the audit of batch E).

        A DAY WHOSE IMPORT PRICE IS NOT KNOWN (no rate on its row; the fallback
        rate passed in is not used) used to be left out whole, so the totals lost that day's
        export income and standing charge as well, though both are known. Now:
          * its export income and its standing charge ARE in the totals
            (export, net, benefit, grid-only and the electricity bill; the
            identity benefit = grid-only - bill + export still holds);
          * its import cost is in NO figure, and its import kWh in none either.
            It is unknown, and it is never counted as 0: `import_unknown_days`
            and `import_unknown_kwh` say how much is missing, and `incomplete`
            is True, so a reader can say the totals are short;
          * `days` and every average are over the fully priced days only, as
            before, so one day's missing price cannot move a daily average.
        With no fully priced day at all, the import, net, benefit, grid-only and
        bill totals are None (not 0, and not a part figure): only the export
        income and the standing charge are known.
        """
        if not subset:
            return dict(self._NO_DAYS)
        total_imp_p = total_exp_p = 0.0
        total_no_solar_p = total_net_p = total_benefit_p = 0.0
        total_elec_wh_gbp = 0.0   # whole-house electric (unit + standing)
        total_st_p = 0.0
        # kWh over the SAME rows the money is computed from — a day
        # skipped for want of a rate must not contribute volume either.
        total_imp_kwh = total_exp_kwh = total_gas_kwh = 0.0
        counted = 0
        free_p = unk_free_p = 0.0       # free-hour credits, on priced and unpriced days
        # The days with no import price: what is known about them.
        unk_days = 0
        unk_exp_p = unk_st_p = unk_exp_kwh = unk_imp_kwh = 0.0
        for r in subset:
            home  = float(r.get("home_kwh",        0) or 0)
            imp_k = float(r.get("grid_import_kwh", 0) or 0)
            exp_k = float(r.get("grid_export_kwh", 0) or 0)
            # Batch H, point 9: a day for which the import or export figure was
            # never read. Its 0.0 is a place-holder, so its import cost is
            # unknown (and its export income is not counted as nought either:
            # the totals are marked incomplete).
            not_read = set(r.get("energy_unknown") or ()) & {"gridImport", "gridExport", "home"}
            credit_p = self._free_credit_gbp(r) * 100.0
            if not_read:
                unk_free_p += credit_p
                unk_days += 1
                unk_st_p += self._row_standing_p(r, fallback_standing_p)
                continue
            try:
                ir = float(r.get("rate_today_p") or 0)
            except (TypeError, ValueError):
                ir = 0
            # A past day is priced only from its own row: never at today's price.
            # Prefer per-record export rate (saved from v5.7 onwards);
            # older records fall back to the live/current export rate.
            try:
                er = float(r.get("export_rate_p") or 0)
            except (TypeError, ValueError):
                er = 0
            if er <= 0:
                er = export_rate_p
            # The day's standing charge, needed twice below: a grid-only
            # home pays exactly the same one, and the whole-house electric
            # column claims to include it.
            st_p  = self._row_standing_p(r, fallback_standing_p)
            exp_p = exp_k * er
            if ir <= 0:
                # No import price: the export income and the standing charge
                # are known and counted; the import cost is left unknown.
                unk_days    += 1
                unk_free_p  += credit_p
                unk_exp_p   += exp_p
                unk_st_p    += st_p
                unk_exp_kwh += exp_k
                unk_imp_kwh += imp_k
                continue

            imp_p       = imp_k * ir
            no_sol_unit = home  * self._row_grid_only_rate_p(r, ir)
            net         = exp_p - imp_p
            # Standing cancels out of the benefit — (no_sol + st) - (imp + st)
            # + exp — so it is computed from the unit-only figures and does
            # NOT change when the standing charge is reported below.
            benefit     = no_sol_unit - imp_p + exp_p
            free_p           += credit_p
            total_imp_p      += imp_p
            total_exp_p      += exp_p
            total_st_p       += st_p
            # Grid-only counterfactual carries the standing charge: the same
            # meter, the same daily charge, just no solar behind it. Without
            # it the column sat ~£0.62/day under the truth while the elec
            # bill beside it included the charge.
            total_no_solar_p += no_sol_unit + st_p
            total_net_p      += net
            total_benefit_p  += benefit
            # Whole-house electric, ALWAYS unit + standing so the column
            # matches its header and the row reads as an identity:
            #   solar benefit = grid-only - elec bill + export earned
            # Settled rows carry frozen bill-exact figures; unsettled rows
            # (Octopus settles ~a day in arrears, so a 7-day window nearly
            # always holds one) previously contributed unit only.
            if r.get("elec_unit_cost_gbp") is not None:
                total_elec_wh_gbp += (float(r.get("elec_unit_cost_gbp") or 0)
                                      + float(r.get("elec_standing_gbp") or 0))
            else:
                total_elec_wh_gbp += (imp_p + st_p) / 100.0
            total_imp_kwh += imp_k
            total_exp_kwh += exp_k
            try:
                total_gas_kwh += float(r.get("gas_kwh") or 0.0)
            except (TypeError, ValueError):
                pass
            counted += 1

        def _g(p):
            return round(p / 100.0, 2)

        missing = {
            "import_unknown_days": unk_days,
            "import_unknown_kwh":  round(unk_imp_kwh, 3),
            "incomplete":          bool(unk_days),
        }
        if counted == 0:
            out = dict(self._NO_DAYS)   # nothing priced: no import figure at all
            if unk_free_p:
                out["free_total_gbp"] = _g(unk_free_p)
            if unk_days:
                out.update(missing)
                out["export_total_gbp"]   = _g(unk_exp_p)
                out["standing_total_gbp"] = _g(unk_st_p)
                out["export_kwh"]         = round(unk_exp_kwh, 3)
            return out

        def _ga(p):
            return round(p / 100.0 / counted, 2)

        # Net and benefit are made of the totals as they are shown.
        def _shown(p):
            return self._pence(_g(p))

        imported = _shown(total_imp_p)
        earned   = _shown(total_exp_p + unk_exp_p)
        credit   = _shown(free_p + unk_free_p)
        net      = earned - imported + credit
        benefit  = (_shown(total_no_solar_p + unk_st_p) - _shown(total_st_p + unk_st_p)
                    + net)

        out = {
            "days":                counted,
            "import_total_gbp":    _g(total_imp_p),
            "export_total_gbp":    _g(total_exp_p + unk_exp_p),
            "no_solar_total_gbp":  _g(total_no_solar_p + unk_st_p),
            "net_total_gbp":       net / 100,
            "benefit_total_gbp":   benefit / 100,
            "free_total_gbp":      _g(free_p + unk_free_p) if free_p + unk_free_p else None,
            "elec_whole_house_total_gbp": round(total_elec_wh_gbp + unk_st_p / 100.0, 2),
            # The averages are a day's figure, over the fully priced days only.
            "elec_whole_house_avg_gbp":   round(total_elec_wh_gbp / counted, 2),
            "import_avg_gbp":      _ga(total_imp_p),
            "export_avg_gbp":      _ga(total_exp_p),
            "no_solar_avg_gbp":    _ga(total_no_solar_p),
            "net_avg_gbp":         _ga(total_net_p + free_p),
            "benefit_avg_gbp":     _ga(total_benefit_p + free_p),
            "standing_total_gbp":  _g(total_st_p + unk_st_p),
            # kWh over the same rows as the money beside them, so a consumer
            # can never pair this window's money with a different set of days:
            # the import kWh of a day with no import price are in
            # import_unknown_kwh, not here.
            "import_kwh":          round(total_imp_kwh, 3),
            "export_kwh":          round(total_exp_kwh + unk_exp_kwh, 3),
            "gas_kwh":             round(total_gas_kwh, 3),
        }
        out.update(missing)
        return out

    def _period_economics_summary(self, export_rate_p, fallback_import_rate_p):
        """Roll up weekly / monthly / yearly economics from daily_history.json.

        Each window returns:
          {"days": N, "import_total_gbp", "export_total_gbp",
           "no_solar_total_gbp", "net_total_gbp", "benefit_total_gbp",
           "benefit_avg_gbp", "no_solar_avg_gbp", "net_avg_gbp",
           "import_avg_gbp", "export_avg_gbp"}

        Each daily record uses its own saved `rate_today_p` (the import rate
        on that day), and a day without one is unknown — Tracker rates change daily so historical days mustn't
        all be valued at today's rate.  Export rate is assumed flat 12p
        across history (Octopus Outgoing 12p has been live since 26-Mar-2026,
        which is when this system started exporting).
        """
        path = os.path.join(self.data_dir, "daily_history.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except (OSError, ValueError):
            records = []
        today = self._today()

        fallback_standing_p = self._current_elec_standing_p()

        def aggregate(subset):
            return self._aggregate_days(subset, export_rate_p,
                                        fallback_import_rate_p, fallback_standing_p)

        # Window selectors
        wk_cutoff   = (today - timedelta(days=7)).isoformat()
        yr_cutoff   = (today - timedelta(days=365)).isoformat()
        month_pref  = today.strftime("%Y-%m")
        week_recs   = [r for r in records if (r.get("date") or "") >= wk_cutoff]
        month_recs  = [r for r in records if (r.get("date") or "").startswith(month_pref)]
        year_recs   = [r for r in records if (r.get("date") or "") >= yr_cutoff]

        return {
            "week":  aggregate(week_recs),
            "month": aggregate(month_recs),
            "year":  aggregate(year_recs),
        }

    def _calendar_months_summary(self, export_rate_p, fallback_import_rate_p,
                                  year=None):
        """Per-month economics for Jan-Dec of `year` (default: current year).

        Returns a list of 12 dicts in calendar order, each containing the
        same shape as _period_economics_summary's aggregate (days, totals,
        averages).  Months with no records report days=0 and None values
        so the dashboard can render "—".
        """
        path = os.path.join(self.data_dir, "daily_history.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except (OSError, ValueError):
            records = []
        now_local = self._now()
        if year is None:
            year = now_local.year

        # Group records by calendar month string ("YYYY-MM")
        by_month = {f"{year:04d}-{m:02d}": [] for m in range(1, 13)}
        for r in records:
            d = r.get("date") or ""
            m_key = d[:7]
            if m_key in by_month:
                by_month[m_key].append(r)

        fallback_standing_p = self._current_elec_standing_p()

        # The same sums as the period summary: one function, so that the two
        # can never price a day differently.
        def aggregate(subset):
            return self._aggregate_days(subset, export_rate_p,
                                        fallback_import_rate_p, fallback_standing_p)

        month_names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                       "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        result = []
        for m in range(1, 13):
            key = f"{year:04d}-{m:02d}"
            entry = aggregate(by_month[key])
            entry["month_key"] = key
            entry["month_name"] = month_names[m - 1]
            entry["partial"]   = (m == now_local.month and year == now_local.year)
            result.append(entry)
        return {"year": year, "months": result}

    def _settle_whole_house_costs(self):
        """Backfill settled whole-house cost fields into daily_history.json rows.

        For each recent day not yet cost-settled, fetch Octopus settled grid-import
        and gas consumption, value them at the rate in force on that day (the saved
        rate_today_p for elec unit, and the standing + gas rates saved on the day
        in daily_history, falling back to the current Kraken ledger only for older
        rows), compute the whole-house bill, and freeze the row.  Gas is the
        gating signal — a day only settles once Octopus has its gas data.  Export
        revenue uses the Sigen-measured daily export (final at midnight, ~0.02%
        accurate) so it needs no settlement wait.

        Review 06-12-2026, in two parts so that no lock is held across the network:
          1. ASK (no lock): read the file, pick the days to ask about, fetch their
             consumption. The loop stops at the first fetch that FAILS (None or an
             exception: Octopus is down or slow, and each further day would cost
             another timeout on the tick thread), and asks about at most
             COST_SETTLE_MAX_DAYS_PER_CYCLE days.
          2. WRITE (DAILY_HISTORY_LOCK): read the file again, and settle each
             fetched day on the row as it stands NOW, by date. A row another
             writer added or re-priced in between is kept, and the money is worked
             out from the fresh row.
        """
        if not self.octopus:
            return
        path = os.path.join(self.data_dir, "daily_history.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except (OSError, ValueError):
            return
        if not records or not isinstance(records, list):
            return

        try:
            fin = self.octopus.get_account_financials()
        except Exception as exc:
            self.logger.debug(f"[CostSettle] financials fetch failed: {exc}")
            return
        has_gas_meter = bool(self.octopus.gas_mprn and self.octopus.gas_serial)
        if not fin or not fin.get("elec") or (has_gas_meter and not fin.get("gas")):
            self.logger.debug("[CostSettle] No ledger rates yet - skipping this cycle")
            return
        elec_standing_p = fin["elec"].get("standing_p")
        gas_unit_p      = (fin.get("gas") or {}).get("unit_p")     if has_gas_meter else 0.0
        gas_standing_p  = (fin.get("gas") or {}).get("standing_p") if has_gas_meter else 0.0
        # Electricity rates are always required; gas rates only when a gas meter exists.
        if elec_standing_p is None or (has_gas_meter and None in (gas_unit_p, gas_standing_p)):
            self.logger.debug("[CostSettle] Ledger missing standing/gas rates - skipping")
            return
        ledger = {
            "elec_standing_p": elec_standing_p,
            "elec_unit_p":     fin["elec"].get("unit_p"),
            "gas_unit_p":      gas_unit_p,
            "gas_standing_p":  gas_standing_p,
            "export_p":        (fin.get("export") or {}).get("unit_p"),
        }

        by_date = {r.get("date"): r for r in records
                   if isinstance(r, dict) and r.get("date")}
        today   = self._today()

        # The days still to settle, newest first, then the ones asked about
        # longest ago first. Without that turn-taking the cap would be spent on
        # the newest day or two every cycle (Octopus settles a day or more in
        # arrears, so they are always unsettled) and an older day would wait
        # for ever.
        waiting = []
        for offset in range(1, self.COST_SETTLE_WINDOW_DAYS + 1):
            date_str = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
            rec = by_date.get(date_str)
            if rec is None or rec.get("cost_settled"):
                continue
            if self._banded_day_without_a_price(rec):
                # No request is spent on a day that could not be settled anyway.
                self._say_unpriced_day_once(date_str)
                continue
            if self._row_rate_p(rec) is None:
                self._say_passed_over_once(date_str, "has no saved price")
                continue
            if "gridExport" in (rec.get("energy_unknown") or ()):
                # Batch H, point 9: the day's export was never read, so its
                # export income is not known and the day is not frozen as
                # settled on a place-holder 0 kWh.
                continue
            waiting.append(date_str)
        # Older days still unsettled, only where the row kept its own standing
        # charge and gas prices (never valued at today's), one request a day each.
        old_asked = getattr(self, "_old_day_asked", None)
        if old_asked is None:
            old_asked = self._old_day_asked = {}
        own = ("elec_standing_p_day",) + (
            ("gas_unit_p_day", "gas_standing_p_day") if has_gas_meter else ())
        for offset in range(self.COST_SETTLE_WINDOW_DAYS + 1, self.COST_OLD_DAYS + 1):
            date_str = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
            rec = by_date.get(date_str)
            if (rec is None or rec.get("cost_settled") or old_asked.get(date_str) == today
                    or self._row_rate_p(rec) is None
                    or any(rec.get(k) is None for k in own)
                    or "gridExport" in (rec.get("energy_unknown") or ())):
                continue
            waiting.append(date_str)
        asked = getattr(self, "_settle_asked", None)
        if asked is None:
            asked = self._settle_asked = {}
        for gone in [d for d in asked if d not in waiting]:
            del asked[gone]
        self._settle_cycle = getattr(self, "_settle_cycle", 0) + 1
        waiting.sort(key=lambda d: asked.get(d, 0))            # stable: newest first within a turn

        fetched = []                               # (date, import kWh, gas kWh, gas m3, rates)
        for date_str in waiting[:self.COST_SETTLE_MAX_DAYS_PER_CYCLE]:
            try:
                imp = self.octopus.get_import_kwh_for_date(date_str)
            except Exception as exc:
                self.logger.debug(f"[CostSettle] consumption fetch error {date_str}: {exc}")
                imp = None
            if imp is None:
                # The fetch itself failed. "No readings yet" is a dict with kwh
                # None, handled below; None means Octopus did not answer.
                self.logger.debug(f"[CostSettle] import fetch failed for {date_str} - "
                                  f"leaving the other days for the next cycle")
                break
            asked[date_str] = self._settle_cycle
            age = self._age_days(date_str)
            if age > self.COST_SETTLE_WINDOW_DAYS:
                old_asked[date_str] = today
            # Import (electricity) must be present and is the DAY-COMPLETENESS signal:
            # a smart electricity meter always reports half-hourly, so 46+ of 48 slots
            # means the day is whole. Octopus settles ~a day in arrears, so the most
            # recent day often has only the first hour or two — freezing that would lock
            # in a near-zero bill permanently (cost_settled). Wait until the day is whole.
            if not imp or imp.get("kwh") is None:
                if age >= self.COST_SAY_AFTER_DAYS:
                    self._say_passed_over_once(date_str, "has no electricity readings "
                                                         "from Octopus")
                continue
            # review 02-10-2026: the gate was a fixed 46, so on the 25-hour clocks-back
            # day (50 slots; next 25-Oct-2026) a day still missing its last 4 slots
            # settled and froze low. Measure against the real length of the local day:
            # 46 of 48 as before, 44 of 46 in March, 48 of 50 in October. An explicit
            # `complete: False` from Octopus (readings stop short of day end) also waits.
            readings, filled = imp.get("readings"), 0
            try:
                import_kwh = float(imp["kwh"])
            except (TypeError, ValueError):
                self.logger.debug(f"[CostSettle] non-numeric import kWh for {date_str}; skipping")
                continue
            if (imp.get("slots", 0) < self._settle_min_slots(date_str)
                    or imp.get("complete") is False):
                patched = None
                if (age >= self.COST_FILL_AFTER_DAYS and readings
                        and imp.get("slots", 0) >= self.COST_FILL_MIN_SLOTS):
                    patched = self._fill_missing_halfhours(date_str, readings,
                                                           "grid_import_kwh")
                if not patched or not patched[1]:
                    if age >= self.COST_SAY_AFTER_DAYS:
                        self._say_passed_over_once(
                            date_str, f"has only {imp.get('slots', 0)} of its "
                                      f"{self._day_slot_count(date_str)} half hours from Octopus")
                    continue
                readings, filled = patched
                have = {a for a, _b, _v in imp["readings"]}
                import_kwh += sum(v for a, _b, v in readings if a not in have)

            # Gas: gate on FULL-DAY COVERAGE, not a 46-slot half-hourly count.
            # Many SMETS1 / daily-read gas meters report ONE reading per day (slots=1),
            # which can never reach 46 — gating on slots strands those users on an
            # estimate forever. But presence alone is NOT enough either: gas settles
            # slower than electricity and can arrive PARTIALLY — on 03-07-2026 the
            # 1 Jul row froze at 0.034 kWh (£0.00) off a single 00:00-00:30 slot.
            # The `complete` flag (readings reach the end of the local day) is true
            # for a whole half-hourly day AND for a daily meter's single 24h reading,
            # but false for a partial day. A user with no gas meter settles on
            # electricity alone, and is not asked about gas at all.
            if has_gas_meter:
                try:
                    gas = self.octopus.get_gas_kwh_for_date(date_str)
                except Exception as exc:
                    self.logger.debug(f"[CostSettle] consumption fetch error {date_str}: {exc}")
                    gas = None
                if gas is None:
                    self.logger.debug(f"[CostSettle] gas fetch failed for {date_str} - "
                                      f"leaving the other days for the next cycle")
                    del asked[date_str]                        # not answered: first again next time
                    break
                if gas.get("kwh") is None:
                    if age >= self.COST_SAY_AFTER_DAYS:
                        self._say_passed_over_once(date_str, "has no gas readings from Octopus")
                    continue   # gas meter configured but not settled yet — wait
                if not gas.get("complete", False):
                    self.logger.debug(
                        f"[CostSettle] gas for {date_str} only partially settled "
                        f"({gas.get('slots', 0)} slot(s), coverage short of day end) - waiting")
                    if age >= self.COST_SAY_AFTER_DAYS:
                        self._say_passed_over_once(date_str, "has only part of its gas readings "
                                                             "from Octopus")
                    continue
                try:
                    gas_kwh = float(gas["kwh"])
                except (TypeError, ValueError):
                    self.logger.debug(f"[CostSettle] non-numeric gas kWh for {date_str}; skipping")
                    continue
                gas_m3 = gas.get("m3")
            else:
                gas_kwh = 0.0
                gas_m3  = None
            rates = self._metered_fields(date_str, readings)
            if filled:
                rates["cost_filled_halfhours"] = filled
            fetched.append((date_str, import_kwh, gas_kwh, gas_m3, rates))

        if not fetched:
            return

        filled_days = []

        def _apply(fresh):
            rows = {r.get("date"): r for r in fresh
                    if isinstance(r, dict) and r.get("date")}
            done = 0
            for date_str, import_kwh, gas_kwh, gas_m3, rates in fetched:
                rec = rows.get(date_str)
                if rec is None or rec.get("cost_settled"):
                    continue
                priced = dict(rec, **rates)
                fields = self._settled_cost_fields(priced, import_kwh, gas_kwh, gas_m3, ledger)
                if fields is None:
                    continue
                rec.update(rates)
                rec.update(fields)
                done += 1
                if rates.get("cost_filled_halfhours"):
                    filled_days.append((date_str, rates["cost_filled_halfhours"]))
            return done

        try:
            settled_n = update_daily_history(path, _apply)
        except Exception as e:
            self.logger.error(f"[CostSettle] Cannot write daily history: {e}")
            return
        for date_str, n in filled_days if settled_n else []:
            self.logger.info(
                f"[CostSettle] {self._day_words(date_str)}: Octopus never sent {n} of its "
                f"{self._day_slot_count(date_str)} half hours, so {'it is' if n == 1 else 'they are'} taken from the "
                f"plugin's own record, and the day is settled.")
        if settled_n:
            self.logger.info(f"[CostSettle] Settled whole-house cost for {settled_n} day(s)")

    @staticmethod
    def _row_rate_p(rec):
        try:
            return float(rec.get("rate_today_p"))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _day_words(date_str):
        try:
            day = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            return date_str
        return f"{day.day} {day:%B}"

    def _say_passed_over_once(self, date_str, why):
        """Why a day is not settled, once a day for each reason."""
        said = getattr(self, "_passed_over_said", None)
        if said is None:
            said = self._passed_over_said = set()
        key = (date_str, why, self._today())
        if key in said:
            return
        said.add(key)
        self.logger.info(f"[CostSettle] {self._day_words(date_str)} {why}, so it is not "
                         f"settled yet.")

    def _say_unpriced_day_once(self, date_str):
        """One line, once for each day while the plugin runs."""
        said = getattr(self, "_unpriced_days_said", None)
        if said is None:
            said = self._unpriced_days_said = set()
        if date_str in said:
            return
        said.add(date_str)
        try:
            day   = datetime.strptime(date_str, "%Y-%m-%d")
            shown = f"{day.day} {day:%B}"
        except ValueError:
            shown = date_str
        # Audit of batch E: this used to end "It settles once the day can be
        # weighed", which was untrue for a day that can never be weighed from
        # our own record. It now says what is done and promises nothing.
        self.logger.info(
            f"[CostSettle] {shown} has no import price of its own: its imports "
            f"could not be weighed by price band when the day was recorded. Its "
            f"import cost is shown as unknown, not worked out at one band's price "
            f"for the whole day, and its bill is left unsettled. Its export income "
            f"and standing charge are still counted, in totals marked incomplete. "
            f"The plugin keeps trying to price the day at each price refresh: from "
            f"its own half-hour record, then from the prices of the tariff the "
            f"account was on that day with Octopus's own half-hour readings. If "
            f"neither can be had, the day stays unknown.")

    @staticmethod
    def _settled_cost_fields(rec, import_kwh, gas_kwh, gas_m3, ledger):
        """The settled-cost fields for one history row, or None when the row has no
        electricity unit rate to value it at. Pure: the row is read, not changed.

        `ledger` holds the current Kraken rates, used only where the row did not
        capture its own on the day.
        """
        # Elec unit rate that applied on this day (saved at midnight). A row with
        # none is not settled: the ledger's rate is the price in force now.
        try:
            elec_unit_p = float(rec.get("rate_today_p"))
        except (TypeError, ValueError):
            return None
        try:
            export_rate_p = float(rec.get("export_rate_p"))
        except (TypeError, ValueError):
            fin_export_p  = ledger.get("export_p")
            export_rate_p = fin_export_p if fin_export_p is not None else DEFAULT_EXPORT_RATE_P
        try:
            export_kwh = float(rec.get("grid_export_kwh", 0.0))
        except (TypeError, ValueError):
            export_kwh = 0.0

        # Standing charges + gas unit rate: prefer the value saved on the
        # day (tariff-change-proof); fall back to the current ledger only for
        # older / backfilled rows that predate per-day capture.
        def _day_rate(key, fallback):
            v = rec.get(key)
            try:
                return float(v) if v is not None else fallback
            except (TypeError, ValueError):
                return fallback
        day_elec_standing_p = _day_rate("elec_standing_p_day", ledger.get("elec_standing_p"))
        day_gas_unit_p      = _day_rate("gas_unit_p_day",      ledger.get("gas_unit_p"))
        day_gas_standing_p  = _day_rate("gas_standing_p_day",  ledger.get("gas_standing_p"))

        elec_unit_cost = import_kwh * elec_unit_p / 100.0
        elec_standing  = day_elec_standing_p / 100.0
        gas_unit_cost  = gas_kwh * day_gas_unit_p / 100.0
        gas_standing   = day_gas_standing_p / 100.0
        bill_p         = sum(Economics._pence(v) for v in
                             (elec_unit_cost, elec_standing, gas_unit_cost, gas_standing))
        export_p       = Economics._pence(export_kwh * export_rate_p / 100.0)

        return {
            "import_kwh_octo":      round(import_kwh, 3),
            "gas_m3":               round(gas_m3, 3) if gas_m3 is not None else None,
            "gas_kwh":              round(gas_kwh, 3),
            "elec_unit_cost_gbp":   round(elec_unit_cost, 2),
            "elec_standing_gbp":    round(elec_standing, 2),
            "gas_unit_cost_gbp":    round(gas_unit_cost, 2),
            "gas_standing_gbp":     round(gas_standing, 2),
            "whole_house_bill_gbp": bill_p / 100,
            "export_revenue_gbp":   export_p / 100,
            "wh_net_gbp":           (export_p - bill_p) / 100,
            "covered":              export_p >= bill_p,
            "cost_settled":         True,
        }
