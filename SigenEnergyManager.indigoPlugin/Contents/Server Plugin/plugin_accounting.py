#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_accounting.py
# Description: The energy accounting, daily history, costs and saved-totals methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The energy accounting, daily history, costs and saved-totals methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 8 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(AccountingMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_accounting.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class AccountingMixin:
    @property
    def _econ(self):
        """The economics engine, built on first use and rebuilt if its inputs change.

        A property rather than something wired in _init_modules because the test
        harness builds a Plugin with __new__ and sets data_dir and octopus
        afterwards. The clock is passed as a late-bound lambda so patching this
        module's _london_now still reaches it.
        """
        octo = getattr(self, "octopus", None)
        econ = getattr(self, "_economics_impl", None)
        data_dir = getattr(self, "data_dir", None)
        if econ is None or econ.data_dir != data_dir or econ.octopus is not octo:
            econ = Economics(getattr(self, "data_dir", None),
                             octopus=octo, logger=self.logger,
                             now_fn=lambda: _london_now(),
                             price_readings=lambda side, day, readings:
                                 self._metered_rate_p(side, day, readings),
                             export_day=lambda day: self._export_day_readings(day))
            self._economics_impl = econ
        return econ

    def _settle_whole_house_costs(self):
        """Delegates to economics.Economics — see that module."""
        return self._econ._settle_whole_house_costs()

    @staticmethod
    def _wh_card_from_row(rec):
        """Delegates to economics.Economics — see that module."""
        return Economics._wh_card_from_row(rec)

    @staticmethod
    def _wh_build_card(import_kwh, export_kwh, elec_unit_p, export_rate_p,
                       elec_standing_p, gas_kwh, gas_unit_p, gas_standing_p,
                       provisional, gas_estimated):
        """Delegates to economics.Economics — see that module."""
        return Economics._wh_build_card(
            import_kwh, export_kwh, elec_unit_p, export_rate_p, elec_standing_p,
            gas_kwh, gas_unit_p, gas_standing_p, provisional, gas_estimated)

    @staticmethod
    def _wh_provisional_from_row(rec, elec_standing_p, gas_unit_p,
                                 gas_standing_p, gas_est_kwh, fin_elec_unit_p,
                                 has_gas=True):
        """Delegates to economics.Economics — see that module.

        Static: it needs no plugin state, so it must not require a data_dir the
        caller may not have set. A test builds a bare Plugin to call exactly this.
        """
        return Economics._wh_provisional_from_row(
            rec, elec_standing_p, gas_unit_p, gas_standing_p, gas_est_kwh,
            fin_elec_unit_p, has_gas)

    def _whole_house_summary(self, import_rate_p, export_rate_p):
        """Delegates to economics.Economics — see that module.

        Today's running counters live in self.store and are passed in; the
        economics module owns no plugin state.
        """
        return self._econ._whole_house_summary(
            import_rate_p, export_rate_p,
            today_import_kwh=self._day_kwh("grid_import_daily_kwh"),
            today_export_kwh=self._day_kwh("grid_export_daily_kwh"))

    def _current_elec_standing_p(self):
        """Delegates to economics.Economics — see that module."""
        return self._econ._current_elec_standing_p()

    @staticmethod
    def _row_standing_p(rec, fallback_p):
        """Delegates to economics.Economics — see that module."""
        return Economics._row_standing_p(rec, fallback_p)

    def _period_economics_summary(self, export_rate_p, fallback_import_rate_p):
        """Delegates to economics.Economics — see that module."""
        return self._econ._period_economics_summary(export_rate_p, fallback_import_rate_p)

    def _compute_export_sync(self, force=False):
        """Compare Sigenergy daily export vs Octopus settled export.

        Window: last EXPORT_SYNC_WINDOW_DAYS settled days
                (skipping the most recent EXPORT_SYNC_SETTLE_DAYS, which
                Octopus may not have published yet).

        Returns a dict:
            {
              "computed_at":  ISO8601 UTC timestamp,
              "window_days":  int,
              "settle_days":  int,
              "tolerance_pct": float,
              "rows": [
                {"date", "sigen_kwh", "octopus_kwh", "diff_kwh",
                 "diff_pct", "status", "slots"}, ...
                status: ok, drift, unsettled, fetch_error, no_sigen_record or
                partial (the day's export was first read after midnight, so
                the plugin's figure is short; left out of every sum)
              ],
              "summary": {
                "days_compared":  int,
                "days_unsettled": int,
                "days_partial":   int,   # the plugin's figure covers part of the day
                "avg_diff_pct":   float | None,
                "worst": {"date", "diff_pct"} | None,
                "all_within_tolerance": bool,
              },
              "available": bool,    # False if no octopus client or no export MPAN
              "reason":   str,      # populated when available=False
            }
        """
        # Hot cache — skip if recent
        cached = self.store.get("export_sync_cache")
        if not force and cached:
            try:
                age = time.time() - float(cached.get("_cached_at", 0))
                if age < self.EXPORT_SYNC_CACHE_TTL:
                    return cached["data"]
            except (TypeError, ValueError):
                pass

        result = {
            "computed_at":   datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "window_days":   self.EXPORT_SYNC_WINDOW_DAYS,
            "settle_days":   self.EXPORT_SYNC_SETTLE_DAYS,
            "tolerance_pct": self.EXPORT_SYNC_TOLERANCE_PCT,
            "rows":          [],
            "summary":       {
                "days_compared":  0,
                "days_unsettled": 0,
                "days_partial":   0,
                "avg_diff_pct":   None,
                "worst":          None,
                "all_within_tolerance": True,
            },
            "available":     True,
            "reason":        "",
        }

        if not self.octopus or not self.octopus.api_key:
            result["available"] = False
            result["reason"]    = "Octopus API key not configured"
            return result
        if not self.export_mpan or not self.export_serial:
            result["available"] = False
            result["reason"]    = (
                "Export MPAN/serial not configured - set OCTOPUS_EXPORT_MPAN "
                "and OCTOPUS_EXPORT_SERIAL in IndigoSecrets.py, or fill in "
                "PluginConfig"
            )
            return result

        # Audit of batch E (06-12-2026): a thread that may not fetch is answered
        # from what is held. The dashboard's web server sets that for its own
        # threads; the cache above lasts six hours and is filled once a day, so
        # for most of the day the first /api/export-sync request used to ask
        # Octopus for a week of readings, one day at a time, before it answered.
        if not force and _octopus_is_memory_only():
            return self._export_sync_from_memory(cached, result)

        # Load daily_history once and index by date
        path = os.path.join(self.data_dir, "daily_history.json")
        history_by_date = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                for rec in json.load(f):
                    d = rec.get("date")
                    if d:
                        history_by_date[d] = rec
        except (OSError, ValueError):
            pass

        # Use Europe/London for "today" (matches _check_midnight)
        today      = _london_now()
        today_date = today.date()

        diffs_for_avg = []
        worst_row     = None

        # Iterate D-(settle_days) back through D-(settle_days+window-1), oldest first
        oldest_offset = self.EXPORT_SYNC_SETTLE_DAYS + self.EXPORT_SYNC_WINDOW_DAYS - 1
        for offset in range(oldest_offset, self.EXPORT_SYNC_SETTLE_DAYS - 1, -1):
            day = today_date - timedelta(days=offset)
            date_str = day.strftime("%Y-%m-%d")

            sigen_rec = history_by_date.get(date_str)
            sigen_kwh = None
            part_day  = False
            if isinstance(sigen_rec, dict):
                try:
                    # A record with no export figure has none: it is not 0 kWh.
                    sigen_kwh = float(sigen_rec.get("grid_export_kwh"))
                except (TypeError, ValueError):
                    sigen_kwh = None
                # The export counter has no second counter to recover a missed
                # midnight from, so a day it was first read late ("late"), or
                # never ("absent"), holds only part of the day's export. That
                # is not a figure to hold against Octopus's whole day.
                sources  = sigen_rec.get("energy_sources")
                part_day = (isinstance(sources, dict)
                            and sources.get("gridExport") in ("late", "absent"))

            try:
                octo = self.octopus.get_export_kwh_for_date(
                    date_str, self.export_mpan, self.export_serial
                )
            except Exception as exc:
                self.logger.debug(f"[ExportSync] Octopus fetch error for {date_str}: {exc}")
                octo = None

            row = {
                "date":        date_str,
                "sigen_kwh":   round(sigen_kwh, 2) if sigen_kwh is not None else None,
                "octopus_kwh": None,
                "diff_kwh":    None,
                "diff_pct":    None,
                "slots":       0,
                "status":      "unsettled",
            }

            if octo is None:
                row["status"] = "fetch_error"
            else:
                row["slots"] = int(octo.get("slots", 0))
                if octo.get("kwh") is None:
                    row["status"] = "unsettled"
                else:
                    row["octopus_kwh"] = round(float(octo["kwh"]), 2)
                    if part_day:
                        row["status"] = "partial"      # shown, never compared
                    elif sigen_kwh is not None:
                        diff = sigen_kwh - row["octopus_kwh"]
                        row["diff_kwh"] = round(diff, 2)
                        # Use the LARGER of the two as the denominator —
                        # protects against tiny Sigenergy values inflating %.
                        denom = max(sigen_kwh, row["octopus_kwh"], 0.001)
                        pct = (diff / denom) * 100.0 if denom > 0 else 0.0
                        row["diff_pct"] = round(pct, 1)
                        # Near-zero export days (winter, rain) — a 0.05 kWh
                        # delta on a 0.07 kWh day reads as 71% but is
                        # operationally meaningless. Force-ok and exclude
                        # from the average / worst summary stats.
                        if denom < self.EXPORT_SYNC_MIN_DAY_KWH:
                            row["status"] = "ok"
                        else:
                            row["status"] = (
                                "ok" if abs(pct) <= self.EXPORT_SYNC_TOLERANCE_PCT
                                else "drift"
                            )
                            diffs_for_avg.append(pct)
                            if worst_row is None or abs(pct) > abs(worst_row["diff_pct"]):
                                worst_row = row
                    else:
                        row["status"] = "no_sigen_record"

            result["rows"].append(row)

        # Summary aggregates
        compared    = [r for r in result["rows"] if r["status"] in ("ok", "drift")]
        unsettled   = [r for r in result["rows"] if r["status"] == "unsettled"]
        result["summary"]["days_compared"]  = len(compared)
        result["summary"]["days_unsettled"] = len(unsettled)
        result["summary"]["days_partial"]   = sum(
            1 for r in result["rows"] if r["status"] == "partial")
        if diffs_for_avg:
            result["summary"]["avg_diff_pct"] = round(
                sum(diffs_for_avg) / len(diffs_for_avg), 2
            )
        if worst_row is not None:
            result["summary"]["worst"] = {
                "date":     worst_row["date"],
                "diff_pct": worst_row["diff_pct"],
            }
        result["summary"]["all_within_tolerance"] = all(
            r["status"] == "ok" for r in compared
        )

        # Cache. Under the state lock (review 06-12-2026): the midnight summary
        # now runs this with no lock held, and every store change is locked.
        with self._state_lock:
            self.store["export_sync_cache"] = {
                "_cached_at": time.time(),
                "data":       result,
            }
        return result

    def _export_sync_from_memory(self, cached, blank):
        """The export comparison for a thread that may not go to Octopus.

        What is held is handed back, however old, marked `refreshing`, and one
        worker is started to bring it up to date: the next request finds the new
        figures. With nothing held yet the answer is "not available" with the
        reason in words, which is what the Dashboards page shows. The copy that
        stays in the cache is never marked.
        """
        self._start_export_sync_refresh()
        data = cached.get("data") if isinstance(cached, dict) else None
        if isinstance(data, dict):
            return dict(data, refreshing=True)
        blank["available"]  = False
        blank["refreshing"] = True
        blank["reason"]     = ("The comparison with Octopus's export readings is being "
                               "worked out. It will be here within a minute or two.")
        return blank

    def _start_export_sync_refresh(self):
        """Run one export comparison on a worker. False when one is running, when
        one was started in the last EXPORT_SYNC_REFRESH_GAP_S seconds, or when the
        state lock is busy.

        Audit of batch H: this runs on the web server's thread, and the manager
        holds the state lock across its Modbus writes (8 to 16 seconds). So it
        waits DASHBOARD_LOCK_WAIT_S for the lock, as the status page does, and
        then starts nothing: the request is answered from memory either way, and
        the next request tries again. Nothing is recorded for a try that gave up,
        so it does not count as a refresh started.
        """
        if not self._state_lock.acquire(timeout=DASHBOARD_LOCK_WAIT_S):
            return False
        try:
            worker = getattr(self, "_export_sync_worker", None)
            if worker is not None and worker.is_alive():
                return False
            started = getattr(self, "_export_sync_worker_at", None)
            now     = time.monotonic()
            if isinstance(started, float) and now - started < self.EXPORT_SYNC_REFRESH_GAP_S:
                return False
            worker = threading.Thread(target=self._export_sync_refresh_worker,
                                      name="ExportSyncRefresh", daemon=True)
            self._export_sync_worker    = worker
            self._export_sync_worker_at = now
            worker.start()
            return True
        finally:
            self._state_lock.release()

    def _export_sync_refresh_worker(self):
        try:
            self._compute_export_sync(force=True)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[ExportSync] refresh failed: {exc!r}")

    def _log_export_sync_summary(self):
        """Emit one INFO line summarising the export-sync window.

        Called from _check_midnight (so it runs once a day) and skipped
        silently if the feature isn't available.
        """
        try:
            data = self._compute_export_sync(force=True)
        except Exception as exc:
            self.logger.error(f"[ExportSync] Summary computation failed: {exc}")
            return
        if not data.get("available", False):
            return  # disabled by config — stay quiet
        s = data["summary"]
        if s["days_compared"] == 0:
            return  # nothing to say yet (cold start, no settled history)
        worst_str = ""
        if s["worst"]:
            worst_str = (
                f"  worst: {s['worst']['date']} "
                f"{s['worst']['diff_pct']:+.1f}%"
            )
        avg_str = (
            f"{s['avg_diff_pct']:+.1f}%"
            if s["avg_diff_pct"] is not None else "n/a"
        )
        flag = "" if s["all_within_tolerance"] else "  [DRIFT >5%]"
        left_out = int(s.get("days_partial") or 0)
        if left_out == 1:
            flag += ("  One day was left out: the plugin's export figure for it "
                     "covers only part of the day.")
        elif left_out > 1:
            flag += (f"  {left_out} days were left out: the plugin's export figures "
                     f"for them cover only part of each day.")
        log(
            f"[ExportSync] {s['days_compared']}d avg diff {avg_str}"
            f"{worst_str}{flag}"
        )

    def _observe_energy_counters(self, data):
        """Feed this cycle's lifetime counters to DailyEnergy and project the day's
        figures into the store.

        v5.89.0 replaced the accumulate-and-reset model. Each daily figure is
        `latest - anchor` on a plant LIFETIME counter (pv 30088, load 30094,
        ESS charge/discharge 30200/30204, grid import/export 30216/30220),
        anchored at Europe/London midnight. The inverter's own daily counters
        (30092, 30566, 30572) are read but never trusted as the figure: they run
        on the inverter's clock and are served only on the cycle they were read.
        They RECOVER a missing anchor (anchor = lifetime - device_daily) and
        cross-check the derived house figure. Design: docs/daily-energy-revamp.md.
        """
        de = getattr(self, "daily_energy", None)
        if de is None:
            return
        today    = _local_today_str()
        readings = readings_from_data(data)
        recovery = recovery_from_data(data)
        fresh    = data.get("_energyReadAt") is not None
        read_at  = float(data.get("_energyReadAt") or data.get("_read_at") or time.time())
        try:
            soc = float(data.get("batterySoc"))
        except (TypeError, ValueError):
            soc = None
        # True on the one poll that finds local midnight has passed since the
        # last observe: the daily-energy object rolls over to the new day below.
        rolled_over = de.today_date is not None and today != de.today_date
        if rolled_over:
            # Local midnight has passed since the last observe. Keep the day just
            # ended as the projection stood (the fallback for any key the anchors
            # cannot settle), and force a fresh read of every lifetime block on the
            # next cycle so the new day's anchor is a post-midnight boundary reading
            # rather than a cached one — the cache is what froze 4/5-Sep-2026.
            self.store["energy_yesterday_projection"] = self._energy_projection_snapshot(de.today_date)
            mb = getattr(self, "modbus", None)
            if mb is not None:
                try:
                    mb.mark_slow_read_due(*ENERGY_BLOCK_KEYS)
                except Exception as exc:
                    self.logger.debug(f"[Energy] could not mark the energy blocks due: {exc}")
        de.observe(readings, read_at, today, soc_pct=soc, recovery=recovery, fresh=fresh)
        try:
            self._note_money_reading()
        except Exception as exc:                            # noqa: BLE001
            self.logger.debug(f"[Economics] meter reading not kept: {exc!r}")
        if de.last_backwards:
            log(f"[Energy] Lifetime counter went BACKWARDS for {', '.join(de.last_backwards)} "
                f"- the plant re-based it; re-anchored from here, so today's figure for it "
                f"restarts at zero", level="WARNING")
        # Review 06-12-2026: and the two ways a figure can be too large to be a
        # day's energy. Each is said once, in words: a number that size in the
        # daily history would be believed.
        if de.last_jumps:
            log(f"[Energy] The inverter's lifetime counter for "
                f"{self._energy_words(de.last_jumps)} rose by more than a day's energy "
                f"between two readings and stayed there. Today's figure for it is "
                f"counted again from the new value.", level="WARNING")
        odd = tuple(de.today().get("implausible") or ())
        if odd and self.store.get("energy_implausible_logged") != (today, odd):
            log(f"[Energy] Today's figure for {self._energy_words(odd)} works out at more "
                f"than {MAX_PLAUSIBLE_DAILY_KWH:.0f} kWh, which a day cannot hold, "
                f"so it is shown as not known until the readings agree again.",
                level="WARNING")
        self.store["energy_implausible_logged"] = (today, odd) if odd else None
        # Audit of batch I: the poll that rolls the day over projects it as a NEW
        # day. A figure the new day has no value for yet (no lifetime counter
        # for it, and the inverter's own daily counter not read on this cycle)
        # used to keep yesterday's total here, not marked awaited, until the
        # midnight task ran a little later. In between, all six went out to the
        # inverter device with the new day's date on them, and the date then
        # stayed beside yesterday's figure. Marked awaited at once, that figure
        # is not written and the date does not move until all six are today's.
        # With all six known this is the same projection as before.
        self._project_daily_energy(data, new_day=rolled_over)
        self._reconcile_daily_energy(data, today)
        self._track_energy_extremes(data)

    # The six day figures in the store, and the name each has in daily_energy.
    DAY_ENERGY_STORE_KEYS = {
        "pv_daily_kwh":                "pv",
        "grid_import_daily_kwh":       "gridImport",
        "grid_export_daily_kwh":       "gridExport",
        "home_daily_kwh":              "home",
        "battery_charge_daily_kwh":    "batteryCharge",
        "battery_discharge_daily_kwh": "batteryDischarge",
    }

    ENERGY_KEY_WORDS = {"pv": "solar", "home": "the house", "gridImport": "grid import",
                        "gridExport": "grid export", "batteryCharge": "battery charge",
                        "batteryDischarge": "battery discharge"}

    def _energy_words(self, keys):
        """The daily-energy keys as a person says them: solar, the house and grid import."""
        return _join_and([self.ENERGY_KEY_WORDS.get(k, f'"{k}"') for k in keys])

    @staticmethod
    def _implausible_latch(value, as_json=False):
        """The "said once" record for an implausible daily figure, in one shape.

        In the store it is (day, (key, ...)) or None, and the check compares it
        to exactly that. JSON has no tuple, so a saved one comes back as
        [day, [key, ...]], which never equals the tuple: read back as it stood
        the line would be said again after every restart. `as_json` gives the
        form to save. Anything that is not a day and a run of names is None.
        """
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return None
        day, keys = value
        if not isinstance(day, str) or not isinstance(keys, (list, tuple)) or not keys:
            return None
        if not all(isinstance(k, str) for k in keys):
            return None
        return [day, list(keys)] if as_json else (day, tuple(keys))

    def _day_kwh(self, store_key, store=None):
        """Today's figure for one of the six daily energy keys, or None when it
        is not known.

        Batch H, point 9 (finding 118's zero). When the inverter cannot be read
        across midnight, the new day's keys start at 0.0 and are listed in
        `energy_keys_awaited` until a reading arrives. The 0.0 is a place-holder,
        not a measurement, and every reader of a day figure comes through here
        so that it is never used as one: an awaited key reads None. So does a
        value that is missing or cannot be read as a number. `store` is a copy
        of the store to read in place of the live one (the dashboard's snapshot).
        """
        store = self.store if store is None else store
        if store_key in (store.get("energy_keys_awaited") or ()):
            return None
        try:
            value = float(store.get(store_key))
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None

    def _project_daily_energy(self, data=None, new_day=False):
        """Write DailyEnergy's figures into the legacy store keys (read-only projection).

        `new_day` is passed by the midnight task, and by the poll that finds the
        day has changed (_observe_energy_counters; when that poll comes first,
        the midnight task passes it again a little later). A figure that cannot
        be worked out yet keeps the last one projected, which is right within a day and
        wrong across midnight: there it is YESTERDAY'S total under today's name
        (review 06-12-2026, a restart or outage spanning midnight). On a new
        day such a key starts again from nothing and the day is marked partial
        until the key has been read, so the planner and the solar-tracking
        check treat today's totals as unfinished and do not plan on them.
        """
        de = getattr(self, "daily_energy", None)
        if de is None:
            return
        t = de.today()
        v = t["values"]
        data = data or {}
        # House: its own lifetime counter; failing that (a firmware without
        # 30094) the identity, which the other five counters give exactly — the
        # plant computes its house figure the same way.
        home = v["home"]
        if home is None and None not in (v["pv"], v["gridImport"], v["gridExport"],
                                         v["batteryCharge"], v["batteryDischarge"]):
            home = round(max(0.0, v["pv"] + v["gridImport"] + v["batteryDischarge"]
                                  - v["gridExport"] - v["batteryCharge"]), 2)
        # Battery flow: lifetime-anchored; failing that (no 30200/30204) the
        # inverter's own daily counters, and only from a cycle that read them.
        chg = v["batteryCharge"]
        dis = v["batteryDischarge"]
        if chg is None and data.get("batteryDailyChargeKwh") is not None:
            chg = float(data["batteryDailyChargeKwh"])
        if dis is None and data.get("batteryDailyDischargeKwh") is not None:
            dis = float(data["batteryDailyDischargeKwh"])
        # The keys today has no figure for yet (see the docstring).
        awaited = set() if new_day else set(self.store.get("energy_keys_awaited") or ())
        for store_key, value in (
            ("pv_daily_kwh",                v["pv"]),
            ("grid_import_daily_kwh",       v["gridImport"]),
            ("grid_export_daily_kwh",       v["gridExport"]),
            ("home_daily_kwh",              home),
            ("battery_charge_daily_kwh",    chg),
            ("battery_discharge_daily_kwh", dis),
        ):
            if value is not None:                 # absent keeps the last projection
                self.store[store_key] = float(value)
                awaited.discard(store_key)
            elif new_day:
                self.store[store_key] = 0.0
                awaited.add(store_key)
        self.store["energy_keys_awaited"] = sorted(awaited)
        self.store["energy_day_partial"] = bool(t["partial"]) or bool(awaited)
        residual = de.residual()
        if residual is not None:
            self.store["energy_balance_kwh"] = residual

    def _export_total_for_ended_day(self, ended_day):
        """The day's export total as it stood when the day ended.

        Review 02-10-2026: since the 5.89.0 revamp the first post-midnight poll
        has already rolled the store over to the new day by the time the midnight
        task runs, so the live key reads about 0 and an Axle window spanning
        midnight was re-based on nothing and settled negative. The projection
        taken at that rollover holds the old day.
        """
        proj = self.store.get("energy_yesterday_projection") or {}
        if proj.get("date") == ended_day and proj.get("gridExport") is not None:
            if "gridExport" in (proj.get("unknown") or ()):
                return None            # a place-holder, not the day's export
            try:
                return float(proj["gridExport"])
            except (TypeError, ValueError):
                pass
        # No projection for that day: the live figure, or None when the live
        # figure is itself only a place-holder (batch H, point 9). Never 0.
        return self._day_kwh("grid_export_daily_kwh")

    def _energy_projection_snapshot(self, date_str=None):
        """The projection as a plain dict, stamped with the day it describes."""
        de = getattr(self, "daily_energy", None)
        t  = de.today() if de is not None else {"sources": {}, "partial": False}
        return {
            "date":             date_str or self.store.get("today_date"),
            "pv":               float(self.store.get("pv_daily_kwh", 0.0) or 0.0),
            "gridImport":       float(self.store.get("grid_import_daily_kwh", 0.0) or 0.0),
            "gridExport":       float(self.store.get("grid_export_daily_kwh", 0.0) or 0.0),
            "home":             float(self.store.get("home_daily_kwh", 0.0) or 0.0),
            "batteryCharge":    float(self.store.get("battery_charge_daily_kwh", 0.0) or 0.0),
            "batteryDischarge": float(self.store.get("battery_discharge_daily_kwh", 0.0) or 0.0),
            "balance":          float(self.store.get("energy_balance_kwh", 0.0) or 0.0),
            "partial":          bool(self.store.get("energy_day_partial", False)),
            "sources":          dict(t.get("sources") or {}),
            # Batch H, point 9: the figures above that are place-holders, because
            # nothing was read for them all day. The numbers stay numbers (the
            # daily record's readers do arithmetic on them); this says which of
            # them are not measurements.
            "unknown":          sorted(self.DAY_ENERGY_STORE_KEYS[k]
                                       for k in (self.store.get("energy_keys_awaited") or ())
                                       if k in self.DAY_ENERGY_STORE_KEYS),
        }

    def _settled_pv_for_date(self, date_str):
        """Settled PV kWh for one past day, read from daily_history.json.

        v5.106.0, for repair_zero_actuals. The daily record is written from
        _energy_day_totals, i.e. the difference of two boundary anchors, so it is
        the figure the accuracy record should have been paired with all along.

        The file is read ONCE per call sequence and held on the instance: the
        repair asks for up to 365 dates, and re-reading a never-pruned history
        file for each of them would turn a startup task into a stall.

        Returns None when the day is absent or unusable, never 0.0 — a zero here
        is indistinguishable from the bug being repaired.
        """
        index = getattr(self, "_settled_pv_index", None)
        if index is None:
            index = {}
            path  = os.path.join(self.data_dir, "daily_history.json")
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for rec in json.load(f) or []:
                        day = rec.get("date")
                        pv  = rec.get("pv_kwh")
                        # A partial day was never anchored on both boundaries, so
                        # its PV is a projection. Grading a forecast against a
                        # guess is the failure this whole repair exists to undo.
                        if day and pv is not None and not rec.get("energy_partial"):
                            index[str(day)] = float(pv)
            except (OSError, ValueError, TypeError) as exc:
                self.logger.debug(f"[Forecast] Cannot index daily history: {exc}")
            self._settled_pv_index = index
        value = index.get(str(date_str))
        return value if (value is not None and value > 0.0) else None

    def _energy_day_totals(self, date_str):
        """The six figures for `date_str`, for the daily record.

        A COMPLETED day is anchor[next day] - anchor[day] — two boundary readings,
        exact by construction, immune to the order the midnight tasks ran in.
        Any key the anchors cannot settle falls back to the projection as it
        stood when that day ended, which is what v5.88 recorded for every key.
        """
        snap = self.store.get("energy_yesterday_projection")
        base = (dict(snap) if isinstance(snap, dict) and snap.get("date") == date_str
                else self._energy_projection_snapshot(date_str))
        de = getattr(self, "daily_energy", None)
        c  = de.completed(date_str) if de is not None else None
        if c is None:
            return base
        v = c["values"]
        still_unknown = set(base.get("unknown") or ())
        for key in ENERGY_KEYS:
            if v[key] is not None:
                base[key] = v[key]
                still_unknown.discard(key)     # the anchors settled it after all
        if v["home"] is None and None not in (v["pv"], v["gridImport"], v["gridExport"],
                                              v["batteryCharge"], v["batteryDischarge"]):
            base["home"] = round(max(0.0, v["pv"] + v["gridImport"] + v["batteryDischarge"]
                                          - v["gridExport"] - v["batteryCharge"]), 2)
            still_unknown.discard("home")
        base["unknown"] = sorted(still_unknown)
        base["sources"] = dict(c["sources"])
        # A day with a figure nobody read is unfinished, whatever the anchors say.
        base["partial"] = bool(c["partial"]) or bool(still_unknown)
        if None not in (v["pv"], v["gridImport"], v["gridExport"], v["batteryCharge"],
                        v["batteryDischarge"]) and base.get("home") is not None:
            base["balance"] = round(v["pv"] + v["gridImport"] + v["batteryDischarge"]
                                    - v["gridExport"] - v["batteryCharge"] - base["home"], 2)
        return base

    def _reconcile_daily_energy(self, data, today):
        """The tripwire: the identity must close and the derived house figure must
        agree with the inverter's own daily counter. Each check warns once per day
        and re-arms when it clears — the 4-Sep-2026 fault (a 10.5 kWh
        disagreement) sat unnoticed for two days because nothing looked.
        """
        de = getattr(self, "daily_energy", None)
        if de is None:
            return
        warned = str(self.store.get("energy_reconcile_warned") or "")
        flags  = set(w for w in warned.split(",") if w.startswith(today + ":"))
        v = de.today()["values"]
        checks = []
        residual = de.residual()
        # The balance check (warn and all-clear alike) waits while power flows hard:
        # the lifetime counters update at different times, so the residual is not
        # meaningful then (see ENERGY_BALANCE_QUIET_W). Unknown power is not quiet-able.
        heavy = False
        for key in ("batteryPowerWatts", "gridPowerWatts"):
            w = (data or {}).get(key)
            if isinstance(w, (int, float)) and not isinstance(w, bool) and abs(w) > ENERGY_BALANCE_QUIET_W:
                heavy = True
        if residual is not None and not heavy:
            through = v["pv"] + v["gridImport"] + v["batteryDischarge"]
            checks.append((
                "balance", abs(residual),
                max(ENERGY_BALANCE_ABS_KWH, ENERGY_BALANCE_FRACTION * through),
                f"energy balance off by {residual:+.2f} kWh so far today (pv {v['pv']:.2f} "
                f"+ import {v['gridImport']:.2f} + discharge {v['batteryDischarge']:.2f} "
                f"- export {v['gridExport']:.2f} - charge {v['batteryCharge']:.2f} - house "
                f"{v['home']:.2f}). Either a midnight anchor is wrong, and the figures come "
                f"right again at the next midnight, or one of the inverter's counters is "
                f"running behind the others and will catch up by itself"))
        device_home = (data or {}).get("homeDailyDirectKwh")
        derived     = self._day_kwh("home_daily_kwh")
        if device_home is not None and derived is not None and v["home"] is not None:
            gap = float(derived) - float(device_home)
            checks.append((
                "house", abs(gap),
                max(ENERGY_BALANCE_ABS_KWH, ENERGY_HOUSE_FRACTION * float(device_home)),
                f"derived house use {float(derived):.2f} kWh disagrees with the inverter's "
                f"own daily counter {float(device_home):.2f} kWh by {gap:+.2f} kWh - the "
                f"house anchor is wrong"))
        # 5.144.1: a check re-arms only once the gap is well inside its bound. On
        # 3-Nov-2026 the battery-charge counter ran about 0.5 kWh ahead of the import
        # counter for 76 minutes of the 2am charge, against a 0.5 kWh bound, and the
        # warning and its all-clear went into the log nine times each.
        for name, gap, bound, message in checks:
            flag = f"{today}:{name}"
            if gap > bound and flag not in flags:
                log(f"[Energy] {message}", level="WARNING")
                flags.add(flag)
            elif gap <= bound * ENERGY_REARM_FRACTION and flag in flags:
                log(f"[Energy] {name} check back within bounds")
                flags.discard(flag)
        self.store["energy_reconcile_warned"] = ",".join(sorted(flags))

    def _track_energy_extremes(self, data):
        """Peak/low SOC and peak PV for the day — unchanged from v5.88, split out."""
        # --- SOC peak/low tracking ---
        soc = data.get("batterySoc", 0.0)
        if soc > self.store["peak_soc"]:
            self.store["peak_soc"] = soc
        if soc < self.store["min_soc"]:
            self.store["min_soc"] = soc

        # --- Peak PV tracking (max generation today + the time it hit) ---
        # The peak is the highest level two readings in a row both reached: one
        # reading on its own can be a stray. It uses the solar figure the pages
        # show, so "now" and "peak" agree. For show only.
        try:
            pv_w = shown_solar_w(_whole_or_none(data.get("pvPowerWatts")),
                                 data.get("pvStrings"))
        except (TypeError, ValueError):
            pv_w = None
        now = time.monotonic()
        # "In a row" is judged by the poll setting, which can be up to 600 s.
        near_s = max(60.0, 2.0 * float(getattr(self, "modbus_poll_s", 0) or 0))
        last = getattr(self, "_last_solar_reading", None)
        self._last_solar_reading = None if pv_w is None else (pv_w, now)
        if pv_w is None or last is None or now - last[1] > near_s:
            return
        reached = min(last[0], pv_w)
        if reached > self.store.get("peak_pv_w", 0):
            self.store["peak_pv_w"]    = reached
            self.store["peak_pv_time"] = _london_wall_clock().strftime("%H:%M")

    def _forget_last_solar_reading(self):
        """So a reading from one day never pairs with one from the next."""
        self._last_solar_reading = None

    # ================================================================
    # Midnight Tasks
    # ================================================================

    def _check_midnight(self):
        # v5.45.0: accumulator rollover is a compound store mutation — locked.
        #
        # THE NETWORK READS ARE MADE OUTSIDE THE LOCK (review 06-12-2026). The
        # midnight task held _state_lock across a Kraken query and up to seven
        # Octopus consumption fetches of 15 s each, so a slow Octopus at midnight
        # stalled every action callback, dashboard request and the Octopus
        # worker with it, for up to two minutes. Now:
        #   * the account rates the day's record keeps are read BEFORE the lock
        #     and passed in;
        #   * the export-sync summary runs AFTER it is released;
        #   * everything that changes the store stays under the lock, and the
        #     rollover does not depend on either read: a failed one leaves the
        #     record without those rates, exactly as a failed read did before.
        prefetched = None
        if self._midnight_task_due(_local_today_str()):
            try:
                _fin = self.octopus.get_account_financials() if self.octopus else None
            except self.StopThread:
                raise
            except Exception:                           # noqa: BLE001
                _fin = None
            prefetched = {"financials": _fin,
                          "import_prices": self._prices_for_day(self.store["today_date"])}
        with self._state_lock:
            ran = self._check_midnight_impl(prefetched=prefetched)
        if ran and prefetched is not None:
            # Daily export-sync check, as before but with no lock held.
            try:
                self._log_export_sync_summary()
            except self.StopThread:
                raise
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[ExportSync] Skipped: {exc}")
        return ran

    def _midnight_task_due(self, today):
        """True when the once-a-day task should run now, for `today` (the London
        date). The one gate, read by _check_midnight before it takes the lock and
        again by _check_midnight_impl under it."""
        if today == self.store["today_date"]:
            return False  # Not yet midnight

        # v5.89.0: give the first post-midnight lifetime read a few minutes to
        # replace the provisional anchor, so the record written below is the
        # difference of two true boundary readings. Bounded — a Modbus outage
        # at midnight must not hold the day's record hostage.
        de = getattr(self, "daily_energy", None)
        if de is not None and de.today_date == today and de.today().get("provisional"):
            midnight = local_midnight_epoch(today)
            if midnight is not None and 0.0 <= time.time() - midnight < MIDNIGHT_ANCHOR_WAIT_S:
                return False
        return True

    def _check_midnight_impl(self, prefetched=None):
        """Run once-daily tasks at local (Europe/London) midnight.

        Naive datetime.now() returns server-local time which may not match
        Europe/London if the host runs UTC, causing accumulators to roll over
        on the wrong calendar day around BST/UTC boundaries.

        `prefetched` is what _check_midnight read from the network before taking
        the lock ({"financials": ...}); it then also runs the export-sync summary
        itself, after the lock. Called without it (directly), this method makes
        both reads itself, as it always did. Returns True when the task ran.
        """
        today = _local_today_str()   # Europe/London (shared with init + accumulator restore)
        if not self._midnight_task_due(today):
            return False
        de = getattr(self, "daily_energy", None)

        # New day
        yesterday = self.store["today_date"]
        log(f"Midnight: recording daily history for {yesterday}")

        # Write the bias-accuracy record for yesterday (pass the date explicitly —
        # datetime.now() inside record_accuracy would give the new day). The
        # morning baseline it consumes was captured by the forecast module itself
        # on yesterday's FIRST complete fetch (day-ahead), and record_accuracy
        # skips if the baseline's date doesn't match — no capture call here
        # (capturing at midnight fed it a same-day hindcast, v5.43 fix).
        #
        # v5.106.0: the ACTUAL comes from the settled boundary totals, NEVER from
        # store["pv_daily_kwh"]. That store key mirrors the inverter's own daily
        # accumulator, which the inverter resets at its midnight — and this task
        # runs at 00:00:0x, after a poll has already copied the reset zero in. So
        # every record written here read 0.0 kWh: 9 of the 10 days to 14-Sep-2026. _compute_correction_bands filters
        # `0.1 < factor`, so the zeros never poisoned the bands — they STARVED
        # them, which is worse for being invisible. The 40 kWh band was still
        # fitted on twelve July/August samples on 15-Sep, returning x1.05 on a
        # month measuring 0.888, so the correction pushed a falling forecast UP.
        # _energy_day_totals is anchor[next day] - anchor[day], settled and exact.
        if self.forecast:
            _acc_pv = None
            try:
                _acc_pv = self._energy_day_totals(yesterday).get("pv")
            except Exception as exc:
                self.logger.warning(
                    f"[Forecast] Settled PV for {yesterday} unavailable ({exc}) - "
                    "skipping the accuracy record rather than writing a wrong one")
            # A missing or zero total is not evidence of a dark day. Skipping keeps
            # the bands on real samples; recording a zero is what broke this.
            if _acc_pv is not None and float(_acc_pv) > 0.0:
                self.forecast.record_accuracy(float(_acc_pv), date_str=yesterday)
            else:
                log(f"[Forecast] No settled PV total for {yesterday} - accuracy "
                    "record skipped (the bias bands keep their existing samples)",
                    level="WARNING")

        # Write daily history — every record kept, no cap since v5.7
        self._write_daily_history(yesterday, prefetched=prefetched)

        # Forecast accuracy: log the rolling 7-day summary so trends are
        # visible without having to read the JSON file.
        try:
            summary = self.forecast.get_accuracy_summary(window_days=7) if self.forecast else {"days": 0}
            if summary["days"] > 0:
                log(
                    f"[Forecast] 7-day accuracy: MAPE {summary['mape_pct']:.1f}%  "
                    f"mean factor {summary['mean_factor']:.2f}  "
                    f"(over: {summary['over_count']}, under: {summary['under_count']})"
                )
            ahead = self.forecast.get_day_ahead_summary(window_days=7) if self.forecast else {"days": 0}
            if ahead["days"] > 0:
                log(
                    f"[Forecast] Tomorrow's figure, last {ahead['days']} days: "
                    f"{ahead['mean_error_kwh']:.1f} kWh out on average "
                    f"against {ahead['mean_actual_kwh']:.1f} kWh made"
                )
        except Exception as exc:
            self.logger.debug(f"Accuracy summary skipped: {exc}")

        # Weekly data-directory backup — once a week on Monday's midnight task.
        # Cheap insurance against accumulator/SoH/daily_history corruption.
        try:
            today_dt = datetime.strptime(today, "%Y-%m-%d")
            if today_dt.weekday() == 0:
                self._backup_data_dir(today)
        except (ValueError, OSError) as exc:
            self.logger.debug(f"[Backup] Skipped: {exc}")

        # Battery State-of-Health snapshot — once a week, on Monday's midnight task.
        # LFP cells typically lose ~0.3%/year of capacity in normal cycling; anything
        # faster is worth flagging.  Cheap to compute and stored as a small JSON ring
        # buffer in data_dir.
        try:
            today_dt = datetime.strptime(today, "%Y-%m-%d")
            if today_dt.weekday() == 0:   # Monday
                self._record_battery_soh_snapshot(today)
        except (ValueError, OSError) as exc:
            self.logger.debug(f"SoH snapshot skipped: {exc}")

        # Daily export-sync check: compare Sigenergy daily export totals against
        # what Octopus has settled (D-3 to D-9). One-line INFO summary, silent
        # if export MPAN isn't configured. Full results are visible on the
        # web dashboard's Export Sync card.
        # Review 06-12-2026: seven Octopus fetches, so _check_midnight runs it
        # after the lock is released. Only a direct call still runs it here.
        if prefetched is None:
            try:
                self._log_export_sync_summary()
            except Exception as exc:
                self.logger.debug(f"[ExportSync] Skipped: {exc}")

        # 5.119.0: close the old day's half-hourly row at midnight. The timer
        # reset below used to skip it, so the energy from the last write before
        # midnight ran on into the new day's first row — the last half-hour of
        # every day was recorded as the first of the next.
        self._log_halfhourly_to_db()

        # Write final daily totals to Indigo variables before reset
        self._write_energy_summary_variables()
        self.store["last_energy_var"] = time.time()

        # A VPP window spanning midnight must keep its export delta intact
        # across the counter reset below, or the settlement figure goes
        # negative (see _vpp_export_anchor_after_midnight). Must run BEFORE
        # the reset — it needs the pre-reset total.
        if self.store.get("vpp_state", VPP_IDLE) == VPP_ACTIVE:
            _pre_total = self._export_total_for_ended_day(yesterday)
            _old_start = self.store.get("vpp_export_start_kwh")
            if _pre_total is None or _old_start is None:
                # Batch H, point 9: the day's export total, or the reading the
                # window started from, is not known. An anchor worked out from a
                # place-holder 0 would settle the window on a made-up figure.
                self.store["vpp_export_start_kwh"] = None
                vpp_log("[VPP] The window spans midnight, and the day's export total "
                        "was not known when the day ended, so the amount this window "
                        "exports cannot be worked out from the inverter's counter. It "
                        "will be reported as not known. What Axle settles is not "
                        "affected.", level="WARNING")
            else:
                self.store["vpp_export_start_kwh"] = _vpp_export_anchor_after_midnight(
                    _old_start, _pre_total)
                vpp_log(f"[VPP] Window spans midnight - export anchor re-based "
                    f"({max(0.0, _pre_total - _old_start):.2f} kWh banked before the rollover)")

        # New day. v5.89.0: the daily figures derive from lifetime counters anchored
        # at this boundary (daily_energy.py) — nothing is zeroed by hand. The
        # projection is refreshed from the object, which already rolled over on
        # the first observe of the new day (or does so here if Modbus was out).
        self.store["peak_soc"]                  = 0.0
        self.store["min_soc"]                   = 100.0
        self.store["peak_pv_w"]                 = 0
        self.store["peak_pv_time"]              = ""
        self._forget_last_solar_reading()
        self.store["today_date"]                = today
        self.store["energy_reconcile_warned"]   = ""
        # Legacy anchors (pre-5.89 accumulators file) — cleared so a downgrade
        # cannot read yesterday's boundary as today's.
        self.store["pv_lifetime_start_kwh"]     = None
        self.store["import_lifetime_start_kwh"] = None
        self.store["export_lifetime_start_kwh"] = None
        if de is not None:
            if de.today_date != today:
                if self.store.get("energy_yesterday_projection") is None:
                    self.store["energy_yesterday_projection"] = self._energy_projection_snapshot(yesterday)
                de.rollover(today)
                mb = getattr(self, "modbus", None)
                if mb is not None:
                    try:
                        mb.mark_slow_read_due(*ENERGY_BLOCK_KEYS)
                    except Exception as exc:
                        self.logger.debug(f"[Energy] could not mark the energy blocks due: {exc}")
            self._project_daily_energy(new_day=True)
        else:
            for _k in ("pv_daily_kwh", "grid_import_daily_kwh", "grid_export_daily_kwh",
                       "home_daily_kwh", "battery_charge_daily_kwh", "battery_discharge_daily_kwh",
                       "energy_balance_kwh"):
                self.store[_k] = 0.0
            self.store["energy_day_partial"] = False

        self._save_accumulators()

        # Rewrite the *_today_* variable set now the accumulators are zeroed —
        # without this the just-ended day's full totals sat in the today
        # variables for up to 30 minutes while yesterday was already inside
        # the month roll-up (a today+month double-count window).
        self._write_energy_summary_variables()
        self.store["last_energy_var"] = time.time()
        return True

    def _shadow_tariff_baseline(self, date_str):
        """Price the observed imports at Tracker and Agile, never reschedule them.

        A true Agile result needs a dispatch simulation (and future prices known
        when decisions were made). This intentionally answers the narrower,
        auditable question: what would the exact imported half-hours have cost
        at each tariff? Missing price coverage yields None rather than a made-up
        total. Evening means slots ending at or after 16:00 local time.
        """
        result = {
            "evening_import_kwh": 0.0, "priced_import_kwh": 0.0,
            "tracker_cost_gbp": None, "agile_cost_gbp": None,
            "priced_slots": 0, "missing_price_slots": 0,
        }
        db_path = os.path.join(self.data_dir, "energy_timeseries.db")
        if not os.path.exists(db_path):
            return result
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            rows = con.execute(
                """SELECT slot_end, grid_import_kwh, tracker_price_p, agile_price_p
                     FROM halfhourly WHERE substr(slot_end, 1, 10) = ?
                     ORDER BY slot_end""", (date_str,)).fetchall()
            con.close()
        except sqlite3.Error as exc:
            self.logger.debug(f"[Shadow] Cannot read tariff baseline: {exc}")
            return result

        tracker_cost = agile_cost = 0.0
        any_import = False
        complete = True
        for slot_end, import_kwh, tracker_p, agile_p in rows:
            try:
                imported = max(0.0, float(import_kwh or 0.0))
            except (TypeError, ValueError):
                continue
            if imported <= 0:
                continue
            any_import = True
            try:
                if int(str(slot_end)[11:13]) >= 16:
                    result["evening_import_kwh"] += imported
            except (TypeError, ValueError):
                pass
            try:
                tracker = float(tracker_p)
                agile = float(agile_p)
            except (TypeError, ValueError):
                complete = False
                result["missing_price_slots"] += 1
                continue
            result["priced_import_kwh"] += imported
            result["priced_slots"] += 1
            tracker_cost += imported * tracker / 100.0
            agile_cost += imported * agile / 100.0
        result["evening_import_kwh"] = round(result["evening_import_kwh"], 3)
        result["priced_import_kwh"] = round(result["priced_import_kwh"], 3)
        if any_import and complete:
            result["tracker_cost_gbp"] = round(tracker_cost, 4)
            result["agile_cost_gbp"] = round(agile_cost, 4)
        return result

    def _forecast_kwh_for(self, date_str):
        """The raw PV forecast total for one local day (5.142.0), on the open-sky
        scale (5.153.0: see openmeteo_forecast.open_sky_today_kwh), which is the
        scale the bank-first threshold and the kept history are on.

        The live forecast when it is for that day and whole, else the last whole
        one seen for it (see _refresh_forecast), else the live figure as before.
        A live forecast built from only some of the arrays is passed over for
        the kept one; _forecast_for_day_is_partial says when it had to be used.
        """
        fc = self.latest_forecast_data or {}
        try:
            if (str(fc.get("forecastDate") or "") == date_str
                    and self._forecast_is_whole(fc)):
                return open_sky_today_kwh(fc)
            kept = (self.store.get("forecast_kwh_by_date") or {}).get(date_str)
            if kept is not None:
                return float(kept)
            return open_sky_today_kwh(fc)
        except (TypeError, ValueError):
            return 0.0

    def _forecast_for_day_is_partial(self, date_str):
        """True when the only forecast held for the day came from some of the
        arrays, so the figure _forecast_kwh_for gives is known to be low."""
        fc = self.latest_forecast_data or {}
        if (self.store.get("forecast_kwh_by_date") or {}).get(date_str) is not None:
            return False
        return (str(fc.get("forecastDate") or "") == date_str
                and not self._forecast_is_whole(fc))

    # The three figures whose late anchor makes a day's money cover only part of it.
    MONEY_ENERGY_KEYS = ("home", "gridImport", "gridExport")

    def _money_is_partial(self, sources):
        """True when any figure the day's money is worked from was anchored late."""
        return any((sources or {}).get(k) == "late"
                   for k in self.MONEY_ENERGY_KEYS)

    @staticmethod
    def _day_after(date_str):
        """The date after `date_str` as text, or "" when it is not a date."""
        try:
            return (datetime.strptime(str(date_str), "%Y-%m-%d")
                    + timedelta(days=1)).strftime("%Y-%m-%d")
        except ValueError:
            return ""

    def _midnight_soc_pct(self, date_str):
        """Battery percentage at the London midnight that starts `date_str`, or None.

        The day's energy anchor first. Failing that, the day's first half-hour
        row, if it starts within 35 minutes of midnight (the rows are labelled
        by the London clock).
        """
        de = getattr(self, "daily_energy", None)
        if de is not None:
            soc = de.soc_at_midnight(date_str)
            if soc is not None:
                return soc
        db_path = os.path.join(self.data_dir, "energy_timeseries.db")
        if not date_str or not os.path.exists(db_path):
            return None
        con = None
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            row = con.execute(
                "SELECT battery_soc_start_pct FROM halfhourly "
                "WHERE slot_start >= ? AND slot_start <= ? ORDER BY slot_start LIMIT 1",
                (f"{date_str}T00:00:00", f"{date_str}T00:35:00")).fetchone()
        except sqlite3.Error as exc:
            self.logger.debug(f"[Economics] battery at midnight {date_str}: {exc}")
            return None
        finally:
            if con is not None:
                con.close()
        return _finite_or_none(row[0], 2) if row else None

    def _day_battery_change(self, date_str, end_pct, day_rate_p, is_today):
        """Economics.battery_change for one day, from its midnight to `end_pct`."""
        return Economics.battery_change(
            self._midnight_soc_pct(date_str), end_pct,
            _as_float(self.pluginPrefs.get("batteryCapacityKwh"), BATTERY_CAPACITY_KWH),
            self._cheapest_import_rate_p(date_str, day_rate_p, is_today))

    def _prices_for_day(self, date_str):
        """The import prices published for one day, or None. Never raises."""
        try:
            return self.octopus.get_import_prices_for_day(date_str) if self.octopus else None
        except Exception as exc:                            # noqa: BLE001
            self.logger.debug(f"[Economics] prices for {date_str}: {exc!r}")
            return None

    @staticmethod
    def _one_price_p(prices):
        """The day's price where it has only one, else None."""
        try:
            values = {round(float(p), 4) for _a, _b, p in prices or []}
        except (TypeError, ValueError):
            return None
        return values.pop() if len(values) == 1 else None

    def _write_daily_history(self, date_str, prefetched=None):
        """Append today's totals to the all-time daily history.

        `prefetched` carries the account rates _check_midnight read before it
        took the state lock ({"financials": ...}, None inside when the read
        failed). Without it the rates are read here, as before.

        Persists both the import rate (`rate_today_p`) and the export rate
        (`export_rate_p`) on every record so that historical economics roll-ups
        use the exact rate that was in effect on each day rather than today's
        live rate.  Without this, a future export-rate change would
        retroactively re-value every past day at the new rate.
        """
        # Capture the export rate as it stood on this day.  Falls back to
        # 12p (Octopus Outgoing flat from 26-Mar-2026) if the live feed
        # hasn't published a value yet.
        try:
            export_rate_p = float(
                (self.latest_rates_data or {}).get("export_rate_p", 0.0)
            )
            if export_rate_p <= 0:
                export_rate_p = DEFAULT_EXPORT_RATE_P
        except (TypeError, ValueError):
            export_rate_p = DEFAULT_EXPORT_RATE_P

        # On a BANDED export tariff one daily number is only meaningful weighted
        # by WHEN the kWh went out — the same day's export is worth two and a
        # half times as much at 17:00 as at 03:00.
        export_rate_p, export_rate_basis = self._export_rate_and_basis(
            date_str, export_rate_p)
        # The single price published for the day being recorded, never the price
        # in force now: after midnight that can already be the new day's.
        if prefetched is not None and "import_prices" in prefetched:
            prices = prefetched["import_prices"]
        else:
            prices = self._prices_for_day(date_str)
        import_rate_p, import_rate_basis = self._import_rate_and_basis(
            date_str, self._one_price_p(prices))
        if import_rate_p is None:
            import_rate_basis = "estimated"
        # 5.148.0: what this day's own use would have cost a kWh from the grid
        # alone, kept with the day like the other two rates.
        grid_only_rate_p, grid_only_rate_basis = self._grid_only_rate_and_basis(
            date_str, import_rate_p)

        # Capture the standing charges + gas unit rate in force on this day, so
        # the whole-house settle values each frozen day at its OWN rates rather
        # than whatever the ledger reads when the settle pass later runs.  A
        # tariff or price-cap change must never retroactively re-value past days.
        day_elec_standing_p = day_gas_unit_p = day_gas_standing_p = None
        if prefetched is not None:
            _fin = prefetched.get("financials")
        else:
            try:
                _fin = self.octopus.get_account_financials() if self.octopus else None
            except Exception:
                _fin = None
        if _fin:
            if _fin.get("elec"):
                day_elec_standing_p = _fin["elec"].get("standing_p")
            if _fin.get("gas"):
                day_gas_unit_p     = _fin["gas"].get("unit_p")
                day_gas_standing_p = _fin["gas"].get("standing_p")

        shadow_tariff = self._shadow_tariff_baseline(date_str)
        try:
            end_soc_pct = round(float(self.latest_inverter_data.get("batterySoc")), 1)
        except (TypeError, ValueError):
            end_soc_pct = None
        shadow_export = round(float(self.store.get("shadow_95_export_foregone_kwh", 0.0)), 3)
        shadow_samples = int(self.store.get("shadow_95_samples", 0) or 0)
        _shadow_live_pct = _as_float(self.pluginPrefs.get("solarOverflowTargetSoc"),
                                     SOLAR_OVERFLOW_TARGET_SOC_PCT)
        _shadow_pct      = self._shadow_target_pct()
        _bf_threshold = min(_as_float(self.pluginPrefs.get("solarOverflowBankFirstMaxKwh"),
                                      SOLAR_OVERFLOW_BANK_FIRST_MAX_KWH),
                            SOLAR_OVERFLOW_BANK_FIRST_KWH_MAX)
        _bf_gate      = min(SOLAR_OVERFLOW_BANK_FIRST_SOC_MAX,
                            max(0.0, _as_float(self.pluginPrefs.get("solarOverflowBankFirstSoc"),
                                               SOLAR_OVERFLOW_BANK_FIRST_SOC_PCT)))

        totals = self._energy_day_totals(date_str)
        record = {
            "date":                 date_str,
            "month":                date_str[:7],
            "pv_kwh":               round(totals["pv"], 2),
            "pv_forecast_kwh":      round(self._forecast_kwh_for(date_str), 2),
            # True when no whole forecast was had all day, so the figure above
            # is the total of only some of the arrays and reads low.
            "pv_forecast_partial":  self._forecast_for_day_is_partial(date_str),
            "grid_import_kwh":      round(totals["gridImport"], 2),
            "grid_export_kwh":      round(totals["gridExport"], 2),
            "home_kwh":             round(totals["home"], 2),
            "battery_charge_kwh":   round(totals["batteryCharge"], 2),
            "battery_discharge_kwh": round(totals["batteryDischarge"], 2),
            # v5.89.0 audit fields: the identity residual, whether any figure was
            # anchored late (a boundary the plugin missed), and how each was anchored.
            "energy_balance_kwh":   round(float(totals.get("balance", 0.0)), 2),
            "energy_partial":       bool(totals.get("partial", False)),
            # Batch H, point 9: the figures above for which nothing was read all
            # day. Their 0.0 is a place-holder; the money totals leave such a
            # day's imports unknown (economics._aggregate_days).
            "energy_unknown":       sorted(totals.get("unknown") or ()),
            "energy_sources":       dict(totals.get("sources") or {}),
            "peak_soc":   round(self.store["peak_soc"], 1),
            "min_soc":    round(self.store["min_soc"], 1),
            "tariff":     self.latest_rates_data.get("tariff_info", {}).get("tariff_key", "?"),
            # v5.110.0: on a banded import tariff this is the day's imports
            # weighted by band, as export_rate_p already was. Tracker days keep
            # the day's single published rate, exactly as before.
            "rate_today_p":   import_rate_p,
            "import_rate_basis": import_rate_basis,
            "grid_only_rate_p":     grid_only_rate_p,
            "grid_only_rate_basis": grid_only_rate_basis,
            "export_rate_p":  round(export_rate_p, 4),
            # How that figure was arrived at: "weighted" means the day's own
            # half-hourly exports were priced against the published bands,
            # "flat" means one price applied all day. A reader of this history
            # can tell an exact figure from an approximate one.
            "export_rate_basis": export_rate_basis,
            "elec_standing_p_day": day_elec_standing_p,
            "gas_unit_p_day":      day_gas_unit_p,
            "gas_standing_p_day":  day_gas_standing_p,
            "import_events": 1 if self.store.get("had_import_today", False) else 0,
            "export_events": self.store.get("export_count_today", 0),
            "vpp_event":  self.store.get("had_vpp_today", False),
            # True when the house read as empty at any time in the day, so the
            # day is left out when ordinary days are measured (review 06-12-2026).
            "away":       bool(self.store.get("away_seen_today")
                               or self.store.get("away_active")),
            "solar_overflow_shadow": {
                "enabled": bool(self.pluginPrefs.get("solarOverflowShadowEnabled", True)),
                # v5.106.0: READ, never literals. These were hardcoded 90.0/95.0 and
                # went on being written after the live target moved to 95 on
                # 31-Aug-2026, so every record for a fortnight named a comparison
                # that was not happening. A record about a setting has to read the
                # setting.
                "live_target_pct":   round(_shadow_live_pct, 1),
                "shadow_target_pct": round(_shadow_pct, 1),
                "samples": shadow_samples,
                # Positive = export the LOWER of the two targets would have made and
                # the higher one withholds. Direction is derived from the pair above,
                # not fixed, so it stays true whichever way the targets sit.
                "estimated_export_foregone_kwh": shadow_export,
                # Why a zero-sample day was zero. Without it a dead experiment and a
                # day with no overflow at all look exactly alike.
                "skipped_reason": str(self.store.get("shadow_skip_reason") or ""),
                "observed_end_soc_pct": end_soc_pct,
                "observed_evening_import_kwh": shadow_tariff["evening_import_kwh"],
                "tariff_baseline": shadow_tariff,
            },
            # Separate from solar_overflow_shadow above, deliberately: that block is a
            # pacing experiment between two SOC targets, and folding a second question
            # into it would make both reports lie.
            "bank_first": {
                "mode":                  "live",
                "threshold_kwh":         _bf_threshold,
                "gate_soc_pct":          _bf_gate,
                # BOTH of these describe 23:59, which is why they are named for it
                # now. They are the last state of the latch, not the verdict that
                # governed the day — see _record_bank_first_metrics.
                "classified_small":          bool(self.store.get("bank_first_small_latched", False)),
                "classified_from_kwh":       round(self._forecast_kwh_for(date_str), 2),
                # The verdict that actually governed the morning, and the forecast it
                # was reached from. v5.106.0 — absent on rows written before it.
                "first_classified_small":    self.store.get("bank_first_first_class_small"),
                "first_classified_from_kwh": self.store.get("bank_first_first_class_kwh"),
                "first_classified_local":    self.store.get("bank_first_first_class_local") or None,
                "promoted_local":            self.store.get("bank_first_promoted_local") or None,
                "forecast_status":       str(self.latest_forecast_data.get("forecastStatus", "")),
                "blocked_samples":       int(self.store.get("bank_first_blocked_samples", 0)),
                "first_block_local":     self.store.get("bank_first_first_block_local") or None,
                "released_local":        self.store.get("bank_first_released_local") or None,
                "minutes_held":          int(self.store.get("bank_first_blocked_samples", 0)),
                "export_withheld_kwh":   round(float(self.store.get("bank_first_withheld_kwh", 0.0)), 3),
                "peak_soc_pct":          round(self.store["peak_soc"], 1),
                "minutes_soc_ge_95":     int(self.store.get("bank_first_minutes_soc_ge_95", 0)),
                "minutes_soc_ge_99":     int(self.store.get("bank_first_minutes_soc_ge_99", 0)),
                # The number that decides whether this feature is free. Zero on every
                # small day means banking cost nothing measurable.
                "clip_boundary_minutes": int(self.store.get("bank_first_clip_boundary_min", 0)),
                "arm_minutes":           int(self.store.get("bank_first_arm_minutes", 0)),
                "first_arm_local":       self.store.get("bank_first_first_arm_local") or None,
                "measured_peak_surplus_kw": round(float(self.store.get("bank_first_peak_surplus_kw", 0.0)), 2),
            },
        }

        # What the battery gained or lost over the day, so yesterday reads the
        # same as it did at 23:59. Saved only; no total is worked from it.
        try:
            end_pct = self._midnight_soc_pct(self._day_after(date_str))
            record.update(self._day_battery_change(
                date_str, end_pct, record.get("rate_today_p"), is_today=False))
            record["battery_start_pct"] = self._midnight_soc_pct(date_str)
            record["battery_end_pct"]   = end_pct
        except Exception as exc:                            # noqa: BLE001
            log(f"[Energy] The battery's change for {date_str} could not be worked out "
                f"({exc!r}). The rest of the day is saved.", level="WARNING")

        path = os.path.join(self.data_dir, "daily_history.json")
        # Under the history lock (review 06-12-2026): the Octopus worker rewrites
        # this file too, and a worker that read it before this append and wrote
        # it back after removed the day just ended, for good. _state_lock is
        # already held here; the other writers never take it inside this lock.
        with _DAILY_HISTORY_LOCK:
            records = []
            unreadable = None
            try:
                if os.path.exists(path):
                    with open(path, "r", encoding="utf-8") as f:
                        records = json.load(f)
                    if not isinstance(records, list):
                        unreadable = "it does not hold a list of days"
            except Exception as exc:                        # noqa: BLE001
                unreadable = str(exc)

            if unreadable is not None:
                # NEVER OVERWRITE HISTORY WE COULD NOT READ (review 02-10-2026). The old
                # `except: pass` left records = [] and the atomic write then replaced
                # every day ever recorded with this one. The bad file is moved aside
                # whole, so nothing is lost, and this day goes into a fresh file.
                aside = f"{path}.unreadable-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
                try:
                    os.replace(path, aside)
                    log(f"Daily history could not be read ({unreadable}); it was moved to "
                        f"{os.path.basename(aside)} untouched and a new file started. "
                        f"Nothing has been deleted.", level="ERROR")
                except OSError as exc:
                    log(f"Daily history could not be read ({unreadable}) and could not be "
                        f"moved aside ({exc}); today's record was NOT written so the file "
                        f"is left exactly as it is.", level="ERROR")
                    records = None
                else:
                    records = []

            if records is not None and any(
                    isinstance(r, dict) and r.get("date") == date_str for r in records):
                # ONE RECORD A DAY (review 06-12-2026). The day reaches this file
                # before today_date reaches accumulators.json, so a stop between
                # the two made the next start run the midnight task for the same
                # day again and append it twice; the week, month and year tables
                # then counted that day twice. The record already there is kept:
                # it was written at the real boundary, from the live totals, and
                # may since have been settled or re-priced. This second one was
                # rebuilt from totals restored after a restart.
                # Said once for each date (audit of batch B): a midnight task
                # that fails further on is run again, and repeated this line
                # every time it came back here.
                if self.store.get("history_duplicate_warned") != date_str:
                    self.store["history_duplicate_warned"] = date_str
                    log(f"Daily history already holds a record for {date_str}; it is kept "
                        f"and no second one is written (the midnight task ran again "
                        f"after a restart).", level="WARNING")
            elif records is not None:
                records.append(record)
                # Retention: keep every record indefinitely (v5.7).  Each record is
                # ~280 bytes; even 50 years of daily data is < 6 MB JSON.  The user
                # explicitly asked to never lose history.  No pruning.
                try:
                    _atomic_write_json(path, records)
                except Exception as e:
                    log(f"Cannot write daily history: {e}", level="ERROR")

        # A free-hour credit already counted for this day goes on its new row.
        try:
            self._write_free_credits_to_history()
        except Exception as exc:                            # noqa: BLE001
            self.logger.debug(f"[FreeHour] credits not put on the daily record: {exc!r}")

        # Reset daily counters
        self.store["had_import_today"]   = False
        self.store["export_count_today"] = 0
        self.store["had_vpp_today"]      = False
        # The new day starts as the house stands now: still empty, still away.
        self.store["away_seen_today"]    = bool(self.store.get("away_active"))
        self.store["shadow_95_export_foregone_kwh"] = 0.0
        self.store["shadow_95_samples"]             = 0
        self.store["shadow_skip_reason"]            = ""
        # Bank-first daily counters. The LATCH is not reset here — it is keyed on the
        # local date inside _record_bank_first_metrics, so it clears itself on the
        # first tick of the new day whether or not midnight recording ran.
        self.store["bank_first_blocked_samples"]   = 0
        self.store["bank_first_withheld_kwh"]      = 0.0
        self.store["bank_first_first_block_local"] = ""
        self.store["bank_first_released_local"]    = ""
        self.store["bank_first_release_logged"]    = False
        self.store["bank_first_minutes_soc_ge_95"] = 0
        self.store["bank_first_minutes_soc_ge_99"] = 0
        self.store["bank_first_clip_boundary_min"] = 0
        self.store["bank_first_arm_minutes"]       = 0
        self.store["bank_first_first_arm_local"]   = ""
        self.store["bank_first_peak_surplus_kw"]   = 0.0

    # ================================================================
    # Battery State-of-Health tracking
    # ================================================================

    def _record_battery_soh_snapshot(self, date_str):
        """Append a weekly SoH snapshot to soh_history.json (data_dir).

        Logs a WARNING if SoH has dropped by more than 2 percentage points in
        the last year, or more than 1 point in the last 4 weeks — either
        indicates faster-than-expected degradation for LFP chemistry and is
        worth investigating (cell imbalance, BMS calibration drift, etc.).
        """
        inv = self.latest_inverter_data or {}
        soh = _finite_or_none(inv.get("batterySoh"), 4)
        if soh is None or soh <= 0.0:
            self.logger.debug("[SoH] No battery health reading yet, so no weekly entry was made.")
            return

        path = os.path.join(self.data_dir, "soh_history.json")
        records, unreadable = [], None
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    records = json.load(f)
                if not isinstance(records, list):
                    unreadable = "it does not hold a list of weekly readings"
        except (OSError, ValueError) as exc:
            unreadable = str(exc)

        if unreadable is not None:
            # Never write over a history that could not be read (review
            # 06-12-2026, as daily_history.json has done since 02-10-2026). This
            # used to start again from an empty list, so one damaged file cost
            # every weekly reading the 52-week check compares against. The bad
            # file is moved aside whole and this week starts a new one.
            aside = f"{path}.unreadable-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            try:
                os.replace(path, aside)
            except OSError as exc:
                log(f"[SoH] The battery health history could not be read ({unreadable}) "
                    f"and could not be moved aside ({exc}). This week's reading was not "
                    f"written, so the file is left exactly as it is.", level="ERROR")
                return
            log(f"[SoH] The battery health history could not be read ({unreadable}). It "
                f"was moved to {os.path.basename(aside)} untouched and a new file "
                f"started. Nothing has been deleted.", level="ERROR")
            records = []

        records.append({"date": date_str, "soh": round(soh, 2)})
        # Keep ~5 years of weekly snapshots (260 entries)
        if len(records) > 260:
            records = records[-260:]
        try:
            # Written to a temporary file and moved into place, so a stop part
            # way through cannot leave half a file behind.
            _atomic_write_json(path, records, indent=None)
        except (OSError, TypeError, ValueError) as exc:
            self.logger.warning(f"[SoH] The battery health history could not be saved: {exc}")

        # Degradation checks — compare against 4-weeks and 52-weeks ago.
        def _lookup(n_weeks_ago):
            if len(records) < n_weeks_ago + 1:
                return None
            entry = records[-(n_weeks_ago + 1)]
            return _finite_or_none(entry.get("soh"), 4) if isinstance(entry, dict) else None

        prev_month = _lookup(4)
        prev_year  = _lookup(52)
        log(f"[SoH] Weekly snapshot: {soh:.1f}% "
            f"(4w ago: {prev_month if prev_month is not None else 'n/a'},  "
            f"52w ago: {prev_year if prev_year is not None else 'n/a'})")
        if prev_month is not None and (prev_month - soh) > 1.0:
            log(
                f"[SoH] WARNING: capacity dropped {prev_month - soh:.1f}% in 4 weeks. "
                f"LFP norm is < 0.1%/4 weeks - investigate BMS / cell balance.",
                level="WARNING",
            )
        if prev_year is not None and (prev_year - soh) > 2.0:
            log(
                f"[SoH] WARNING: capacity dropped {prev_year - soh:.1f}% in 52 weeks. "
                f"Expected LFP degradation is ~0.3%/year - consider raising with installer.",
                level="WARNING",
            )

    def _init_timeseries_db(self):
        """Create energy_timeseries.db in data_dir if it does not already exist."""
        db_path = os.path.join(self.data_dir, "energy_timeseries.db")
        con = None
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            con.execute("""
                CREATE TABLE IF NOT EXISTS halfhourly (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    slot_start       TEXT    NOT NULL UNIQUE,
                    slot_end         TEXT    NOT NULL,
                    grid_import_kwh  REAL    NOT NULL DEFAULT 0.0,
                    grid_export_kwh  REAL    NOT NULL DEFAULT 0.0,
                    pv_kwh           REAL    NOT NULL DEFAULT 0.0,
                    home_kwh         REAL    NOT NULL DEFAULT 0.0,
                    battery_soc_start_pct REAL,
                    battery_soc_end_pct   REAL,
                    battery_net_kwh  REAL,
                    tracker_price_p  REAL,
                    agile_price_p    REAL,
                    manager_action   TEXT,
                    battery_charge_kwh    REAL,
                    battery_discharge_kwh REAL
                )
            """)
            # Existing installations have the older table. SQLite only gained
            # ADD COLUMN support suitable for this small migration long ago;
            # inspect first so startup remains idempotent.
            columns = {row[1] for row in con.execute("PRAGMA table_info(halfhourly)")}
            for _col in ("agile_price_p", "battery_charge_kwh", "battery_discharge_kwh"):
                if _col not in columns:
                    con.execute(f"ALTER TABLE halfhourly ADD COLUMN {_col} REAL")
            con.commit()
            log(f"[Timeseries] DB ready: {db_path}")
        except sqlite3.Error as exc:
            log(f"[Timeseries] DB init failed: {exc}", level="ERROR")
        finally:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass

    def _init_money_readings(self):
        """The lifetime counters as they stood at each clock half hour, so that
        money can be priced between them. For show: no decision reads it."""
        con = None
        try:
            con = sqlite3.connect(os.path.join(self.data_dir, "energy_timeseries.db"),
                                  timeout=5.0)
            con.execute("CREATE TABLE IF NOT EXISTS money_readings (read_at REAL PRIMARY KEY, "
                        "grid_import REAL, grid_export REAL, home REAL)")
            con.commit()
        finally:
            if con is not None:
                con.close()

    def _note_money_reading(self):
        """Keep the first reading of all three counters in each half hour."""
        latest = getattr(getattr(self, "daily_energy", None), "latest", None) or {}
        keys = ("gridImport", "gridExport", "home")
        if any(k not in latest for k in keys):
            return
        read = {k: (float(latest[k]["read_at"]), float(latest[k]["kwh"])) for k in keys}
        bucket = int(min(t for t, _v in read.values()) // 1800)
        last = self.store.get("money_reading_bucket")
        if last is not None and bucket <= last:
            return
        con = None
        try:
            if last is None:
                self._init_money_readings()
            con = sqlite3.connect(os.path.join(self.data_dir, "energy_timeseries.db"),
                                  timeout=5.0)
            if last is None:
                row = con.execute("SELECT read_at FROM money_readings "
                                  "ORDER BY read_at DESC LIMIT 1").fetchone()
                if row and bucket <= int(row[0] // 1800):
                    self.store["money_reading_bucket"] = int(row[0] // 1800)
                    return
            con.execute("INSERT OR REPLACE INTO money_readings VALUES (?,?,?,?)",
                        (read["gridImport"][0], read["gridImport"][1],
                         read["gridExport"][1], read["home"][1]))
            con.commit()
            self.store["money_reading_bucket"] = bucket
        finally:
            if con is not None:
                con.close()

    def _log_halfhourly_to_db(self):
        # v5.45.0: reads/advances store anchors — locked (local sqlite, fast).
        with self._state_lock:
            return self._log_halfhourly_to_db_impl()

    def _log_halfhourly_to_db_impl(self):
        """Append one half-hourly slot to energy_timeseries.db.

        Computes energy deltas since the last write. On the very first call
        (anchors are None) the deltas would span an unknown period so the
        row is skipped and anchors are seeded for the next call instead.

        Returns True when the anchors were changed (a row written, or the anchors
        seeded afresh), so the tick can save them at once; otherwise None.

        Review 06-12-2026 (findings 9, 66, 68, 69). The anchors now survive a
        restart (accumulators.json), so four cases that used to be masked by the
        re-seed on every start are handled here:
          * no battery reading yet: nothing is written and nothing is seeded;
          * anchors restored from disk that are OLDER than the last row in the
            database (a kill between the row and the save): not used, because the
            row would be merged into the one already there and counted twice;
          * more than three hours since the anchor: no row, one WARNING naming the
            gap and the kWh, anchors seeded afresh;
          * a failed write: the anchors stay where they are, so the next row
            carries this period as well.
        """
        db_path = os.path.join(self.data_dir, "energy_timeseries.db")
        if not os.path.exists(db_path):
            return

        # Labels in London time (review 06-12-2026): the day filters that read
        # these rows back use London's date and London's 4pm.
        now_dt    = _london_wall_clock()
        now_epoch = time.time()
        slot_end  = now_dt.strftime("%Y-%m-%dT%H:%M:%S")
        # 5.119.0: the row's energy is everything since the anchor, so its start
        # is the anchor's time. It used to be labelled "the thirty minutes before
        # now" whatever the gap, and at midnight (see _check_midnight_impl) the
        # first row of each day carried ~55 minutes under a 30-minute label that
        # began at 00:00. Falls back to the old label when the anchor time is
        # unknown (the first row after an upgrade) or implausible.
        slot_start_dt = now_dt - timedelta(seconds=ENERGY_VAR_INTERVAL)
        gap = None                                   # time since the anchor, when known
        try:
            anchor_at = datetime.fromisoformat(str(self.store.get("hh_anchor_at") or ""))
            # THE GAP IS REAL ELAPSED TIME (review 06-12-2026). Taken from the
            # two labels it was wrong on both clock-change nights: an hour long
            # in March, so 2 hours 5 minutes read as 3 hours 5 and a good row
            # was thrown away, and an hour short in October, so 3 and a half
            # hours went into one row. The anchor now carries the moment it was
            # taken; one saved before that has only its label, which is used.
            anchor_epoch = _finite_or_none(self.store.get("hh_anchor_epoch"), 3)
            if anchor_epoch is not None:
                gap = timedelta(seconds=now_epoch - anchor_epoch)
            else:
                gap = now_dt - anchor_at
            if timedelta(0) < gap <= timedelta(hours=3):
                slot_start_dt = anchor_at
                # THE NIGHT THE CLOCKS GO BACK (batch H, point 10). The anchor
                # was labelled before 2am summer time and now is after 1am
                # winter time, so the anchor's label can be LATER than now's:
                # the row was written 01:45 to 01:15, ending before it began,
                # and the readers that turn the two labels back into times
                # dropped it. When the clock has gone back between the two (the
                # labels are closer together than the time that really passed),
                # the row is labelled by its end: it starts that real length of
                # time before it. The night the clocks go forward needs nothing:
                # 00:45 to 02:15 is in the right order and reads back as the
                # half hour it was.
                if (anchor_epoch is not None
                        and (now_dt - anchor_at) < gap - timedelta(minutes=1)):
                    slot_start_dt = now_dt - gap
        except (TypeError, ValueError, OverflowError):
            gap = None
        slot_start = slot_start_dt.strftime("%Y-%m-%dT%H:%M:%S")

        # v5.89.0: deltas of the LIFETIME counters between two writes. The old
        # form subtracted the daily store and clamped at zero, which threw away
        # the pre-midnight part of the slot spanning midnight every night —
        # winter_import_forecast.py had already noticed "44-47 of 48 slots".
        de   = getattr(self, "daily_energy", None)
        snap = de.lifetime_snapshot() if de is not None else {}
        inv_data  = self.latest_inverter_data or {}
        cap_kwh   = _as_float(self.pluginPrefs.get("batteryCapacityKwh"), "35.04")
        need = ("pv", "gridImport", "gridExport", "home")
        if any(k not in snap for k in need):
            return                                   # no complete reading yet — next slot
        # Finding 68: no battery reading is not 0%. latest_inverter_data is empty
        # until the first good poll, while `snap` can already be complete (it is
        # restored from disk), so a start during an inverter outage seeded the
        # anchor at 0% and the next row showed a charge of up to 35 kWh that
        # never happened. Nothing is written or seeded until a reading arrives.
        try:
            cur_soc = float(inv_data["batterySoc"])
        except (KeyError, TypeError, ValueError):
            return
        anchor     = self.store.get("hh_anchor_lifetime")
        anchor_soc = self.store.get("hh_anchor_soc_pct")

        def _seed():
            self.store["hh_anchor_lifetime"] = dict(snap)
            self.store["hh_anchor_soc_pct"]  = cur_soc
            self.store["hh_anchor_at"]       = slot_end
            self.store["hh_anchor_epoch"]    = now_epoch
            self.store.pop("hh_anchor_restored", None)
            return True

        # Seed anchors on first call (or an upgrade from the pre-5.89 daily-store
        # anchors) — skip writing this slot, its period is unknown.
        if not isinstance(anchor, dict) or any(k not in anchor for k in need):
            return _seed()

        # Finding 9: anchors that came back from accumulators.json are checked
        # once against the database before their first use. If the last row
        # written ends LATER than the anchor, the plugin stopped between writing
        # that row and saving, and a row built from this anchor would start at the
        # same slot_start and be ADDED to the one already there. The check is
        # made once only: in ordinary running a merged row (the clocks-back hour)
        # can leave an older row with a later end, and that is not a stale anchor.
        if self.store.get("hh_anchor_restored"):
            last_end = None
            chk = None
            try:
                chk = sqlite3.connect(db_path, timeout=5.0)
                found = chk.execute(
                    "SELECT slot_end FROM halfhourly ORDER BY id DESC LIMIT 1").fetchone()
                last_end = found[0] if found else None
            except sqlite3.Error as exc:
                # Cannot tell, so neither use the anchors nor throw them away:
                # the next slot asks again.
                log(f"[Timeseries] Could not read the last row to check the saved "
                    f"markers ({exc}); trying again at the next slot", level="ERROR")
                return
            finally:
                if chk is not None:
                    try:
                        chk.close()
                    except sqlite3.Error:
                        pass
            saved_at = str(self.store.get("hh_anchor_at") or "")
            if last_end and saved_at and str(last_end) > saved_at:
                log(f"[Timeseries] The half-hourly markers saved at {saved_at} are older "
                    f"than the last row written ({last_end}), so they are not used: the "
                    f"record starts again from now, and the energy since that row is left "
                    f"out rather than counted twice. The daily totals are not affected.",
                    level="WARNING")
                return _seed()
            self.store.pop("hh_anchor_restored", None)

        def _delta(key):
            if key not in snap or key not in anchor:
                return None
            # max() guards a meter reset only; lifetime counters never go down.
            return round(max(0.0, snap[key] - anchor[key]), 4)

        delta_pv     = _delta("pv")
        delta_import = _delta("gridImport")
        delta_export = _delta("gridExport")
        delta_home   = _delta("home")
        delta_charge = _delta("batteryCharge")
        delta_dischg = _delta("batteryDischarge")
        battery_net  = round((cur_soc - (anchor_soc if anchor_soc is not None else cur_soc))
                             * cap_kwh / 100.0, 4)

        # Finding 69: after more than three hours with no row (the Mac asleep, a
        # long stop now that the anchors survive a restart) every kWh since the
        # anchor used to go into ONE row labelled as the last thirty minutes. That
        # row is not written: the stretch is a hole in the half-hourly record,
        # named once in the log, and the record starts again from now. The daily
        # totals come from DailyEnergy and are not touched by this.
        if gap is not None and gap > timedelta(hours=3):
            _mins          = int(gap.total_seconds() // 60)
            _hours, _mins  = divmod(_mins, 60)
            log(f"[Timeseries] No half-hourly row was written for {_hours} "
                f"{'hour' if _hours == 1 else 'hours'} {_mins} "
                f"{'minute' if _mins == 1 else 'minutes'} (since "
                f"{anchor_at.strftime('%H:%M on %d %b')}). That stretch is left out of "
                f"the half-hourly record rather than shown as one half hour: "
                f"{round(delta_home, 1):g} kWh used by the house, "
                f"{round(delta_pv, 1):g} kWh generated, "
                f"{round(delta_import, 1):g} kWh imported and "
                f"{round(delta_export, 1):g} kWh exported. "
                f"The daily totals are not affected.", level="WARNING")
            return _seed()

        # Tracker price from tariff monitor device state
        tracker_p = None
        try:
            tariff_dev = self._find_device("tariffMonitor")
            if tariff_dev:
                rate_str = tariff_dev.states.get("rateToday", "")
                if rate_str:
                    tracker_p = float(rate_str)
        except Exception:
            pass

        # Agile's published half-hourly rate for this same observed slot. It is
        # gathered even while Tracker is active solely for the shadow tariff
        # baseline; it never feeds the manager unless Agile is actually active.
        agile_p = None
        now_utc = datetime.now(timezone.utc)
        try:
            for start, rate in reversed(self.latest_rates_data.get("shadow_agile_slots", [])):
                if start <= now_utc < start + timedelta(minutes=30):
                    agile_p = float(rate)
                    break
        except (TypeError, ValueError):
            agile_p = None

        action = ""
        if self.latest_decision:
            action = str(self.latest_decision.action)

        con     = None
        written = False
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            # A slot that already exists is ADDED TO, never dropped (review
            # 02-10-2026). The labels are naive local time, so the clocks-back night
            # repeats 01:00-02:00 and the second pass collided with the first:
            # INSERT OR IGNORE threw away about an hour of energy while the anchors
            # moved on. Merging keeps every kWh; the repeated hour simply shows as
            # one hour holding both passes.
            con.execute(
                """INSERT INTO halfhourly
                   (slot_start, slot_end,
                    grid_import_kwh, grid_export_kwh, pv_kwh, home_kwh,
                    battery_soc_start_pct, battery_soc_end_pct, battery_net_kwh,
                    tracker_price_p, agile_price_p, manager_action,
                    battery_charge_kwh, battery_discharge_kwh)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(slot_start) DO UPDATE SET
                    slot_end            = excluded.slot_end,
                    grid_import_kwh     = grid_import_kwh + excluded.grid_import_kwh,
                    grid_export_kwh     = grid_export_kwh + excluded.grid_export_kwh,
                    pv_kwh              = pv_kwh + excluded.pv_kwh,
                    home_kwh            = home_kwh + excluded.home_kwh,
                    battery_soc_end_pct = excluded.battery_soc_end_pct,
                    battery_net_kwh     = COALESCE(battery_net_kwh, 0)
                                          + COALESCE(excluded.battery_net_kwh, 0),
                    battery_charge_kwh  = COALESCE(battery_charge_kwh, 0)
                                          + COALESCE(excluded.battery_charge_kwh, 0),
                    battery_discharge_kwh = COALESCE(battery_discharge_kwh, 0)
                                          + COALESCE(excluded.battery_discharge_kwh, 0)""",
                (slot_start, slot_end,
                 delta_import, delta_export, delta_pv, delta_home,
                 anchor_soc, cur_soc, battery_net,
                 tracker_p, agile_p, action,
                 delta_charge, delta_dischg)
            )
            con.commit()
            written = True
        except sqlite3.Error as exc:
            log(f"[Timeseries] Write failed: {exc}; the next row will carry this "
                f"period as well", level="ERROR")
        finally:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass

        # Advance anchors — only once the row is in the database (finding 66).
        # They used to move on after a failed write too, so that slot's energy
        # was never written anywhere; left where they are, the next row starts
        # from the same anchor and carries both periods.
        if not written:
            return
        self.store["hh_anchor_lifetime"] = dict(snap)
        self.store["hh_anchor_soc_pct"]  = cur_soc
        self.store["hh_anchor_at"]       = slot_end
        self.store["hh_anchor_epoch"]    = now_epoch
        return True

    # ------------------------------------------------------------------
    # House energy cost (5.149.0)
    # ------------------------------------------------------------------
    def _load_house_cost(self):
        """The ledger as last saved, or a fresh one. Never raises."""
        try:
            path = os.path.join(self.data_dir, HOUSE_COST_FILE)
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    return HouseCostLedger(json.load(fh))
        except Exception as exc:
            log(f"[HouseCost] Could not read {HOUSE_COST_FILE} ({exc!r}), "
                f"starting the totals again", level="WARNING")
        return HouseCostLedger()

    def _save_house_cost(self):
        ledger = getattr(self, "house_cost", None)
        if ledger is None:
            return
        try:
            _atomic_write_json(os.path.join(self.data_dir, HOUSE_COST_FILE),
                               ledger.to_state())
        except Exception as exc:
            log(f"[HouseCost] Save failed: {exc!r}", level="WARNING")

    def _house_cost_prices(self):
        """(import price in force, price for the battery's first contents), pence.

        Either may be None. The first contents are priced at the cheap band of a
        time-of-use tariff, because that is when this house fills the battery;
        on any other tariff at the price in force.
        """
        rates = self.latest_rates_data or {}
        key   = (rates.get("tariff_info") or {}).get("tariff_key", TARIFF_UNKNOWN)
        try:
            now_p, _tomorrow = self._rates_for_tariff(key, rates)
        except Exception:
            now_p = None
        seed_p = (rates.get(key) or {}).get("cheap_p") if isinstance(rates.get(key), dict) else None
        return _as_float(now_p, None), _as_float(seed_p, None)

    def _house_cost_step(self, data):
        """Feed one fresh inverter reading to the ledger. Caller holds the lock."""
        ledger = getattr(self, "house_cost", None)
        if ledger is None:
            return
        try:
            rate_p, seed_p = self._house_cost_prices()
            ledger.step(
                data.get("_read_at", time.time()),
                data.get("gridPowerWatts"), data.get("batteryPowerWatts"),
                data.get("homePowerWatts"), data.get("batterySoc"),
                _as_float(self.pluginPrefs.get("batteryCapacityKwh"), BATTERY_CAPACITY_KWH),
                rate_p, seed_price_p=seed_p)
        except Exception as exc:
            log(f"[HouseCost] Step failed: {exc!r}", level="WARNING")

    def _publish_house_cost(self):
        """Write the totals to Indigo variables in the Sigenergy folder.

        house_energy_kwh_total and house_energy_cost_gbp_total only ever rise, so
        another plugin prices a stretch of time as the change in pounds over the
        change in kWh. battery_energy_cost_p is blank until it is known.
        """
        ledger = getattr(self, "house_cost", None)
        if ledger is None:
            return
        with self._state_lock:
            kwh   = ledger.house_kwh
            gbp   = ledger.house_cost_p / 100.0
            batt  = ledger.battery_price_p()
        values = (f"{kwh:.4f}", f"{gbp:.5f}", "" if batt is None else f"{batt:.2f}")
        try:
            folder_id = self._sigenergy_folder_id()
        except Exception as exc:
            log(f"[HouseCost] No Sigenergy variable folder: {exc!r}", level="WARNING")
            return
        for name, value in zip(HOUSE_COST_VARIABLES, values):
            try:
                _write_var(self, name, folder_id, value, only_if_changed=True)
            except Exception as exc:
                log(f"[HouseCost] Update failed '{name}': {exc!r}", level="WARNING")

    def _write_energy_summary_variables(self):
        """
        Write today's running energy totals and battery decision to Indigo variables
        in the Sigenergy folder. Called every 30 min and at midnight.
        Variables created automatically if they do not exist.
        """
        try:
            folder_id = self._sigenergy_folder_id()
            with self._state_lock:   # v5.45.0: snapshot the inputs, write unlocked
                # Batch H, point 9: a figure with no reading since midnight is
                # None here and is written as an EMPTY variable, never as 0.
                pv     = self._day_kwh("pv_daily_kwh")
                imp    = self._day_kwh("grid_import_daily_kwh")
                exp    = self._day_kwh("grid_export_daily_kwh")
                home   = self._day_kwh("home_daily_kwh")
                peak   = round(self.store.get("peak_soc",               0.0), 1)
                minsoc = round(self.store.get("min_soc",              100.0), 1)
            # Self-sufficiency = share of home load NOT met by grid import. On a
            # zero-load day (home=0) nothing was needed from the grid, so that's 100%
            # — matches the dashboard's get_dashboard_data computation (was 0.0 here,
            # an inconsistency between the Indigo variable and the dashboard).
            if imp is None or home is None:
                sself = None                      # not known until both are read
            else:
                sself = (round(max(0.0, (1 - imp / home) * 100), 1)
                         if home > 0 else 100.0)

            def _shown(value):
                return "" if value is None else str(round(value, 2))

            decision = self.latest_decision
            action   = str(decision.action)  if decision else ""
            reason   = str(decision.reason)  if decision else ""

            updates = [
                ("sigen_today_pv_kwh",       _shown(pv)),
                ("sigen_today_import_kwh",   _shown(imp)),
                ("sigen_today_export_kwh",   _shown(exp)),
                ("sigen_today_home_kwh",     _shown(home)),
                ("sigen_today_self_suff_pct", "" if sself is None else str(sself)),
                ("sigen_today_peak_soc",     str(peak)),
                ("sigen_today_min_soc",      str(minsoc)),
                ("sigen_decision_action",    action),
                ("sigen_decision_reason",    reason),
            ]
            for var_name, value in updates:
                try:
                    _write_var(self, var_name, folder_id, value)
                except Exception as exc:
                    log(f"[Energy Vars] Update failed '{var_name}': {exc}",
                        level="WARNING")
            # v5.41: republish the Octopus cost/rate variables from the bill-exact
            # ledger + economics (they had no active writer and went stale).
            self._write_cost_variables(folder_id)
        except Exception as exc:
            log(f"[Energy Vars] _write_energy_summary_variables failed: {exc}",
                level="WARNING")

    def _cost_vars_economics(self):
        """Minimal economics for _write_cost_variables: whole-house today +
        month periods ONLY. get_dashboard_data() builds the entire dashboard
        payload (including three parses of the ever-growing daily_history.json)
        and was being invoked inside the _state_lock-holding tick every ~30
        minutes just for these two blocks (v5.43).
        Rate resolution mirrors get_dashboard_data's three-tier fallback.
        """
        rates   = self.latest_rates_data or {}
        tracker = rates.get("tracker", {})
        export_rate_p = self._export_rate_live_p()
        import_rate_p = None
        try:
            r = float(tracker.get("today_p") or 0.0)
            if r > 0:
                import_rate_p = r
        except (TypeError, ValueError):
            pass
        if import_rate_p is None:
            tariff_dev = self._find_device("tariffMonitor")
            if tariff_dev:
                try:
                    r = float(tariff_dev.states.get("rateToday", "") or 0.0)
                    if r > 0:
                        import_rate_p = r
                except (TypeError, ValueError):
                    pass
        if import_rate_p is None:
            try:
                if "elec_unit_rate_p" in indigo.variables:
                    r = float(indigo.variables["elec_unit_rate_p"].value or 0.0)
                    if r > 0:
                        import_rate_p = r
            except (TypeError, ValueError, KeyError):
                pass
        # v5.110.0: the tracker bucket is empty on Flux, so price TODAY by band.
        if import_rate_p is None:
            import_rate_p = self._flux_import_band_p() if self._import_tariff_is_banded() else None
        import_rate_p, today_export_rate_p = self._live_rates_today_p(
            import_rate_p, export_rate_p)
        periods = self._period_economics_summary(
            export_rate_p          = export_rate_p,
            fallback_import_rate_p = import_rate_p,
        )
        try:
            whole_house = self._whole_house_summary(
                import_rate_p = import_rate_p,
                export_rate_p = today_export_rate_p,
            )
        except Exception as exc:
            self.logger.debug(f"[WholeHouse] summary failed: {exc}")
            whole_house = None
        return {"whole_house": whole_house, "periods": periods}

    def _write_cost_variables(self, folder_id):
        """v5.41: republish the orphaned Octopus cost/rate variables.

        elec_*/gas_*/export_*/account_balance lost their writer when the old
        Octopus consumption script was retired, so they froze (elec_unit_rate_p
        weeks behind the live Tracker rate, account_balance_gbp stuck at 0).
        weekly_home_digest.py and get_dashboard_data's import-rate fallback both
        read elec_unit_rate_p, so keeping it live here makes this the single
        source of truth. Rates + balance come from get_account_financials (the
        Kraken ledger — already cached, no duplicate fetch); today/month costs
        from the live economics (no recompute → no drift). Fully guarded so a
        Kraken/economics hiccup leaves the values in place rather than blanking
        them, and never disturbs the sigen_* writes that ran before it.
        """
        updates = []
        # ---- bill-exact rates + balance (Kraken ledger, cached ~30 min) ----
        try:
            fin = self.octopus.get_account_financials() if self.octopus else None
        except Exception as exc:
            fin = None
            log(f"[Cost Vars] financials fetch failed: {exc}", level="WARNING")
        if fin:
            elec = dict(fin.get("elec") or {})
            gas  = fin.get("gas") or {}
            exp  = dict(fin.get("export") or {})
            # v5.110.0: a banded tariff's "unit rate" is the band in force NOW.
            # The ledger is cached for half an hour, so read the band at write
            # time rather than trusting the price captured at fetch time.
            if self._import_tariff_is_banded():
                _band = self._flux_import_band_p()
                if _band is not None:
                    elec["unit_p"] = _band
            if self._export_tariff_is_banded():
                _band = self._flux_export_band_p()
                if _band is not None:
                    exp["unit_p"] = _band
            # The three *_tariff_name variables had no writer since the Octopus
            # script was retired, so they still named Tracker and Outgoing.
            for _var, _side in (("elec_tariff_name", elec), ("export_tariff_name", exp),
                                ("gas_tariff_name", gas)):
                if _side.get("display_name"):
                    updates.append((_var, str(_side["display_name"])))
            if elec.get("unit_p") is not None:
                updates.append(("elec_unit_rate_p", f"{float(elec['unit_p']):.4f}"))
            if elec.get("standing_p") is not None:
                updates.append(("elec_standing_charge_p", f"{float(elec['standing_p']):.4f}"))
            if gas.get("unit_p") is not None:
                updates.append(("gas_unit_rate_p", f"{float(gas['unit_p']):.4f}"))
            if gas.get("standing_p") is not None:
                updates.append(("gas_standing_charge_p", f"{float(gas['standing_p']):.4f}"))
            if exp.get("unit_p") is not None:
                rp = f"{float(exp['unit_p']):.4f}"
                updates.append(("export_rate_p", rp))
                updates.append(("export_rate",   rp))   # legacy alias kept for any old consumer (digest now reads export_rate_p)
            if fin.get("balance_gbp") is not None:
                updates.append(("account_balance_gbp", f"{float(fin['balance_gbp']):.2f}"))
        # ---- today/month costs from the live economics (single source, no recompute) ----
        try:
            econ = self._cost_vars_economics() or {}
            whole = econ.get("whole_house") or {}
            wh   = whole.get("today") or {}
            yday = whole.get("yesterday") or {}
            mon  = (econ.get("periods") or {}).get("month") or {}

            def _add(name, val):
                if val is not None:
                    try:
                        updates.append((name, f"{float(val):.2f}"))
                    except (TypeError, ValueError):
                        pass

            def _add_kwh(name, val):
                # 3 dp to match the kWh convention these variables have always
                # used; costs stay at 2. A None means "not known yet" and must
                # leave the variable alone rather than writing a confident 0.
                if val is not None:
                    try:
                        updates.append((name, f"{float(val):.3f}"))
                    except (TypeError, ValueError):
                        pass
            _add("elec_today_cost_gbp",       wh.get("electric_gbp"))
            _add("gas_today_cost_gbp",        wh.get("gas_gbp"))
            _add("export_today_revenue_gbp",  wh.get("export_gbp"))
            _add("combined_today_actual_gbp", wh.get("bill_gbp"))
            # ---- the kWh behind those costs (v5.61.0) --------------------
            # These nine variables have existed since the Octopus-script era
            # and have had NO writer since it was retired (12-Apr-2026), so
            # they sat frozen beside live £ figures — export_today_kwh read
            # 0.000 next to an export_today_revenue_gbp of £2.12. They are
            # published from the SAME card the money comes from, so the pair
            # can never contradict each other again.
            _add_kwh("elec_today_kwh",       wh.get("import_kwh"))
            _add_kwh("gas_today_kwh",        wh.get("gas_kwh"))
            _add_kwh("export_today_kwh",     wh.get("export_kwh"))
            _add_kwh("elec_yesterday_kwh",   yday.get("import_kwh"))
            _add_kwh("gas_yesterday_kwh",    yday.get("gas_kwh"))
            _add_kwh("export_yesterday_kwh", yday.get("export_kwh"))
            # Companion flag: the today card's gas component is an ESTIMATE
            # (most recent settled day's kWh at current rates) until Octopus
            # settles the day — surface that to variable consumers, who can't
            # see the API payload's provisional/gas_estimated flags.
            if wh.get("provisional") is not None:
                updates.append(("combined_today_is_provisional",
                                "true" if wh.get("provisional") else "false"))
            if mon.get("days") == 0 and not mon.get("import_unknown_days"):
                # (Audit of batch E: a month whose only days have no import
                # price is NOT a month at zero. Its cost is unknown and the
                # variable is left as it is; the export income is still written.)
                # A successful history read with no rows yet this month: the
                # month genuinely starts at zero. (Rows are written at the
                # FOLLOWING midnight, so the whole 1st of each month has none —
                # skipping here kept the closed month's totals showing all day.)
                updates.append(("elec_month_cost_gbp",     "0.00"))
                updates.append(("export_month_revenue_gbp", "0.00"))
                updates.append(("elec_month_kwh",   "0.000"))
                updates.append(("gas_month_kwh",    "0.000"))
                updates.append(("export_month_kwh", "0.000"))
            else:
                # Whole-house basis (unit + standing from settled rows) so the
                # month figure matches elec_today_cost_gbp's basis; falls back
                # to the unit-only aggregate for pre-settle installs.
                _add("elec_month_cost_gbp",
                     mon.get("elec_whole_house_total_gbp")
                     if mon.get("elec_whole_house_total_gbp") is not None
                     else mon.get("import_total_gbp"))
                _add("export_month_revenue_gbp", mon.get("export_total_gbp"))
                _add_kwh("elec_month_kwh",   mon.get("import_kwh"))
                _add_kwh("gas_month_kwh",    mon.get("gas_kwh"))
                _add_kwh("export_month_kwh", mon.get("export_kwh"))
        except Exception as exc:
            log(f"[Cost Vars] economics read failed: {exc}", level="WARNING")
        # ---- write ----
        if not updates:
            return
        for name, value in updates:
            try:
                _write_var(self, name, folder_id, value)
            except Exception as exc:
                log(f"[Cost Vars] update '{name}': {exc}", level="WARNING")
        elec_rate = next((v for n, v in updates if n == "elec_unit_rate_p"), "-")
        # Log-on-change only: on Tracker the rate changes once a day, so the
        # ~48 identical heartbeat lines this produced were pure noise. The
        # routine confirmation drops to debug (Indigo's toggle, not log()).
        if elec_rate != self.store.get("cost_vars_last_logged_rate"):
            self.store["cost_vars_last_logged_rate"] = elec_rate
            log(f"[Cost Vars] published {len(updates)} Octopus cost/rate variables "
                f"(elec unit rate {elec_rate}p)")
        else:
            self.logger.debug(
                f"[Cost Vars] published {len(updates)} Octopus cost/rate variables "
                f"(elec unit rate {elec_rate}p)")

    @staticmethod
    def _resettle_day_money(rec):
        """Work a settled day's money out again from its (new) rates. Same sums as
        economics._settle_whole_house_costs; a day not yet settled is left for it."""
        if not rec.get("cost_settled"):
            return
        try:
            exp_kwh = float(rec.get("grid_export_kwh") or 0.0)
            exp_p   = float(rec.get("export_rate_p"))
        except (TypeError, ValueError):
            return
        update = {}
        try:
            bill = float(rec.get("whole_house_bill_gbp"))
        except (TypeError, ValueError):
            return
        try:
            # The import side, only where the row carries its own rate: the settle
            # fell back to the ledger rate for a row without one, and that stands.
            unit_cost = float(rec.get("import_kwh_octo")) * float(rec.get("rate_today_p")) / 100.0
            bill = sum(Economics._pence(v) for v in (
                unit_cost, rec.get("elec_standing_gbp"), rec.get("gas_unit_cost_gbp"),
                rec.get("gas_standing_gbp"))) / 100
            update["elec_unit_cost_gbp"]   = round(unit_cost, 2)
            update["whole_house_bill_gbp"] = bill
        except (TypeError, ValueError):
            pass
        revenue = Economics._pence(exp_kwh * exp_p / 100.0)
        net     = revenue - Economics._pence(bill)
        update.update({
            "export_revenue_gbp": revenue / 100,
            "wh_net_gbp":         net / 100,
            "covered":            net >= 0,
        })
        rec.update(update)

    # ================================================================
    # Accumulator Persistence
    # ================================================================

    def _save_accumulators(self):
        """Save daily accumulators to disk (survives plugin reload).

        Best-effort throughout — called from control paths (flood-target and
        lockout changes) that must never fail because a save couldn't run.
        """
        try:
            path = os.path.join(self.data_dir, "accumulators.json")
        except Exception as e:
            self.logger.warning(f"Cannot save accumulators: {e}")
            return
        # v5.45.0: build + write under the lock so the saved snapshot is
        # internally consistent (RLock — locked callers nest fine; the
        # atomic file write is local and fast).
        with self._state_lock:
            self._save_accumulators_locked(path)

    def _save_accumulators_locked(self, path):
        """Build + write the accumulators payload. Caller holds the lock."""
        data = {
            "pv_daily_kwh":              self.store["pv_daily_kwh"],
            "grid_import_daily_kwh":     self.store["grid_import_daily_kwh"],
            "grid_export_daily_kwh":     self.store["grid_export_daily_kwh"],
            "home_daily_kwh":            self.store["home_daily_kwh"],
            "peak_soc":                  self.store["peak_soc"],
            "min_soc":                   self.store["min_soc"],
            "peak_pv_w":                 self.store.get("peak_pv_w", 0),
            "peak_pv_time":              self.store.get("peak_pv_time", ""),
            "today_date":                self.store["today_date"],
            # Daily event flags must survive a same-day restart after dispatch.
            "had_vpp_today":             bool(self.store.get("had_vpp_today", False)),
            "had_import_today":          bool(self.store.get("had_import_today", False)),
            "away_seen_today":           bool(self.store.get("away_seen_today", False)),
            # Review 02-10-2026: the export count was lost on a same-day restart,
            # so the day's export_events under-reported.
            "export_count_today":        int(self.store.get("export_count_today", 0) or 0),
            "pv_lifetime_start_kwh":     self.store["pv_lifetime_start_kwh"],
            "import_lifetime_start_kwh": self.store["import_lifetime_start_kwh"],
            "export_lifetime_start_kwh": self.store["export_lifetime_start_kwh"],
            "battery_charge_daily_kwh":    self.store.get("battery_charge_daily_kwh", 0.0),
            "battery_discharge_daily_kwh": self.store.get("battery_discharge_daily_kwh", 0.0),
            "energy_balance_kwh":          self.store.get("energy_balance_kwh", 0.0),
            "energy_day_partial":          bool(self.store.get("energy_day_partial", False)),
            # Batch H, point 9: WHICH figures have had no reading since midnight.
            # It was not saved, so a restart in that stretch brought the
            # place-holder 0.0 back as if it were a reading.
            "energy_keys_awaited":         sorted(self.store.get("energy_keys_awaited") or ()),
            "energy_reconcile_warned":     self.store.get("energy_reconcile_warned", ""),
            # Review 06-12-2026: the "more than a day can hold" line is said once
            # per day and set of figures. It was not saved, so every restart on
            # such a day said it again. JSON has no tuple: see _implausible_latch.
            "energy_implausible_logged":   self._implausible_latch(
                self.store.get("energy_implausible_logged"), as_json=True),
            "energy_yesterday_projection": self.store.get("energy_yesterday_projection"),
            # v5.90.0: the intraday tracking accumulators (the morning survives a restart)
            "pv_track_date":               self.store.get("pv_track_date", ""),
            "pv_track_actual_kwh":         self.store.get("pv_track_actual_kwh", 0.0),
            "pv_track_forecast_kwh":       self.store.get("pv_track_forecast_kwh", 0.0),
            "pv_track_clipped_min":        self.store.get("pv_track_clipped_min", 0.0),
            "pv_track_last_hour":          self.store.get("pv_track_last_hour"),
            # 5.152.0: which hour keys those sums were made on (see _update_pv_tracking)
            "pv_track_hour_keys":          self.store.get("pv_track_hour_keys"),
            # v5.89.0: the lifetime anchors the daily figures derive from. Carries
            # its own dates, so it is restored whatever day the plugin starts on.
            "daily_energy":                (self.daily_energy.to_dict()
                                            if getattr(self, "daily_energy", None) is not None
                                            else None),
            # Log-only 90% vs 95% daytime pacing counterfactual. Persist it so a
            # restart cannot turn a partial day into an apparently clean day.
            "shadow_95_export_foregone_kwh": self.store.get("shadow_95_export_foregone_kwh", 0.0),
            "shadow_95_samples":             self.store.get("shadow_95_samples", 0),
            # Bank-first day state. Persisted so a restart cannot turn a held morning
            # into an apparently clean day, and so the day's classification survives —
            # otherwise a lunchtime restart re-reads a forecast that has already
            # drifted and can reclassify a day that was settled hours ago.
            "bank_first_small_latched":      self.store.get("bank_first_small_latched", False),
            "bank_first_latch_date":         self.store.get("bank_first_latch_date", ""),
            "bank_first_blocked_samples":    self.store.get("bank_first_blocked_samples", 0),
            "bank_first_withheld_kwh":       self.store.get("bank_first_withheld_kwh", 0.0),
            "bank_first_first_block_local":  self.store.get("bank_first_first_block_local", ""),
            "bank_first_released_local":     self.store.get("bank_first_released_local", ""),
            "bank_first_logged_date":        self.store.get("bank_first_logged_date", ""),
            "bank_first_release_logged":     self.store.get("bank_first_release_logged", False),
            "bank_first_minutes_soc_ge_95":  self.store.get("bank_first_minutes_soc_ge_95", 0),
            # Review 02-10-2026: the Flux proof survives a restart, so a restart
            # during an Octopus outage does not switch Flux control off. It is
            # restored whatever the day; its own fetched_at limits its life.
            "flux_account_evidence":         self.store.get("flux_account_evidence") or {},
            "bank_first_minutes_soc_ge_99":  self.store.get("bank_first_minutes_soc_ge_99", 0),
            "bank_first_clip_boundary_min":  self.store.get("bank_first_clip_boundary_min", 0),
            "bank_first_arm_minutes":        self.store.get("bank_first_arm_minutes", 0),
            "bank_first_first_arm_local":    self.store.get("bank_first_first_arm_local", ""),
            "bank_first_peak_surplus_kw":    self.store.get("bank_first_peak_surplus_kw", 0.0),
            # v5.110.2: these four were added to the seed, the reset, the setter AND
            # the restore by v5.106.0, but never here — so every restart lost them and
            # the next classification re-stamped them with the CURRENT time and the
            # CURRENT forecast. That is precisely the fault v5.106.0 was written to
            # remove, reintroduced one dict down. 15-Sep-2026 filed its first
            # classification at 15:50 and 17-Sep at 19:03, both of them simply the
            # first evaluation after a restart.
            "bank_first_first_class_kwh":    self.store.get("bank_first_first_class_kwh"),
            "bank_first_first_class_small":  self.store.get("bank_first_first_class_small"),
            "bank_first_first_class_local":  self.store.get("bank_first_first_class_local", ""),
            "bank_first_promoted_local":     self.store.get("bank_first_promoted_local", ""),
            # v5.111.3, and listed here FIRST for the reason the paragraph above
            # gives: without these two a restart loses the classified forecast and
            # the opening line falls back to printing no figure at all.
            "bank_first_latched_small_kwh":   self.store.get("bank_first_latched_small_kwh"),
            "bank_first_latched_small_local": self.store.get("bank_first_latched_small_local", ""),
            # Storm state is NOT day-specific (a warning can span midnight) — persist it
            # so a restart during an active warning doesn't re-send the Pushover.
            "storm_alerted_level":       self.store.get("storm_alerted_level", "none"),
            "storm_level":               self.store.get("storm_level", "none"),
            "storm_feed_lost_owed":      str(self.store.get("storm_feed_lost_owed") or ""),
            # 5.153.1: when the peak sale last stopped as too small. Kept so a
            # restart inside the peak still asks for 1 kWh before selling again.
            "flux_sale_paused_at":       self._flux_sale_pause_text(),
            # Review 06-12-2026 (finding 9): the half-hourly record's anchors. They
            # lived in memory only, so every restart seeded them afresh and the
            # energy since the last row, plus the downtime, never reached
            # energy_timeseries.db. Restored whatever the day; the recorder checks
            # them against the database before their first use.
            "hh_anchor_lifetime":        (dict(self.store["hh_anchor_lifetime"])
                                          if isinstance(self.store.get("hh_anchor_lifetime"), dict)
                                          else None),
            "hh_anchor_soc_pct":         self.store.get("hh_anchor_soc_pct"),
            "hh_anchor_at":              self.store.get("hh_anchor_at"),
            "hh_anchor_epoch":           self.store.get("hh_anchor_epoch"),
            # Saving Sessions notified-event ids — not day-specific, persisted so a
            # restart between the announcement and the session can't re-send the push.
            "saving_sessions_notified":  list(self.store.get("saving_sessions_notified") or [])[-200:],
            # Permanently-refused joins, persisted for the same reason: a restart
            # must not turn a settled "Octopus said no" back into an hourly retry.
            "saving_sessions_join_refused":
                list(self.store.get("saving_sessions_join_refused") or [])[-200:],
            "saving_sessions_not_our_region":
                list(self.store.get("saving_sessions_not_our_region") or [])[-200:],
            # WARN-ONCE LATCHES. Persisted for exactly the reason above, and it
            # is not a nicety: an in-memory latch is a warn-once-PER-RESTART
            # latch, which on a plugin restarted several times in a working day
            # is not "once" at all. Measured 12-Sep-2026: the settlement
            # divergence warning had fired 18 times over 6 days, every one about
            # the SAME 11-Aug event — a fault already found and fixed in v5.61.1,
            # about a window a month old that nobody can now do anything about.
            # A warning that cannot be acted on and cannot be cleared only
            # teaches the reader to skim warnings.
            "settlement_warned":
                list(self.store.get("settlement_warned") or [])[-200:],
            "vpp_settled_unpaid_seen":
                list(self.store.get("vpp_settled_unpaid_seen") or [])[-200:],
            "vpp_email_refusal_seen":
                list(self.store.get("vpp_email_refusal_seen") or [])[-200:],
            # Review 06-12-2026 (finding 50): the Axle site this ledger has been
            # read for. Kept across restarts, or the first sign-in link found
            # after a restart, whoever's it was, would become the account.
            "axle_site_id":              str(self.store.get("axle_site_id") or ""),
            # Happy Hour: the anchor is the ONLY way the free-kWh figure survives a
            # restart mid-window without double-counting, so it is persisted on entry.
            "happy_hour_import_active":  bool(self.store.get("happy_hour_import_active")),
            "happy_hour_anchor_kwh":     self.store.get("happy_hour_anchor_kwh"),
            "happy_hour_battery_anchor_kwh": self.store.get("happy_hour_battery_anchor_kwh"),
            "happy_hour_target_soc":     (self.store.get("import_target_soc")
                                          if self.store.get("happy_hour_import_active")
                                          else None),
            "happy_hour_free_kwh":       self.store.get("happy_hour_free_kwh", 0.0),
            # v5.112.0 booking: which notes have gone out (so a restart cannot
            # resend a booking or a reminder), which slots Octopus refused (so a
            # restart does not retry them hourly), and the day's free windows and
            # kWh (so a restart mid-Sunday still reports the whole day).
            "happy_hour_notes_sent":
                list(self.store.get("happy_hour_notes_sent") or [])[-200:],
            "happy_hour_book_refused":
                list(self.store.get("happy_hour_book_refused") or [])[-200:],
            "happy_hour_booked_codes":
                list(self.store.get("happy_hour_booked_codes") or [])[-200:],
            "happy_hour_confirmed_codes":
                list(self.store.get("happy_hour_confirmed_codes") or [])[-200:],
            "happy_hour_dropped_codes":
                list(self.store.get("happy_hour_dropped_codes") or [])[-200:],
            # Pushovers that did not go and cannot be written again (finding 77).
            "unsent_pushes":
                _unsent_pushes.clean(self.store.get("unsent_pushes")),
            "day_shapes_announced":
                [int(x) for x in (self.store.get("day_shapes_announced") or [])],
            "happy_hour_used":           self.store.get("happy_hour_used") or {},
            # Restart-critical control state. These also live in pluginPrefs,
            # but runtime pref writes only reach .indiPref on a GRACEFUL
            # shutdown — a crash or hard-kill (plausible in exactly the
            # power-cut scenario the lockout exists for) lost both. This file
            # is written on every change, so it is the authoritative copy.
            "flood_prev_target_soc":     self.store.get("flood_prev_target_soc") or 0,
            "power_restored_time":       self.pluginPrefs.get("powerRestoredTime", ""),
            # Outage state is NOT day-specific either — persist it so a plugin
            # restart mid-outage doesn't re-send the 'grid LOST' alert or
            # under-report the RESTORED duration.
            "power_cut_started_at":      (self.store["power_cut_started_at"].isoformat()
                                          if self.store.get("power_cut_started_at") else ""),
            "power_cut_events":          list(self.store.get("power_cut_events", [])),
            # Axle VPP window — restart-critical control state. A window can span
            # midnight, so it is restored regardless of day. Written on every
            # transition (see _vpp_transition) so a restart or crash mid-window
            # resumes WITHOUT relying on Axle still returning the active event —
            # the endpoint may drop it once live (Predbat issue #3051).
            "vpp_state":                 self.store.get("vpp_state", VPP_IDLE),
            "vpp_event":                 (_serialise_vpp_event(self.store.get("vpp_event"))
                                          if self.store.get("vpp_state", VPP_IDLE) != VPP_IDLE
                                          else None),
            "vpp_pre_charge_soc":        self.store.get("vpp_pre_charge_soc", 0.0),
            "vpp_export_start_kwh":      self.store.get("vpp_export_start_kwh", 0.0),
            "vpp_charge_stopped":        self.store.get("vpp_charge_stopped", False),
            "vpp_cutoff_raised":         self.store.get("vpp_cutoff_raised", False),
            "vpp_floor_deferred":        self.store.get("vpp_floor_deferred", False),
            "vpp_flux_carries":          self.store.get("vpp_flux_carries", False),
            "vpp_is_daytime":            self.store.get("vpp_is_daytime", False),
            # The live export mode (0x02 bank / 0x05 / 0x06). Without it, the
            # first verify after a mid-window restart expects the 0x06 default
            # and "corrects" a daytime window's register to it — verify runs
            # BEFORE the act step whose _drive_vpp_export would re-decide, so
            # the spurious write lands first and costs a real mode-switch
            # settle (~26 s of degraded export, measured 15-Jun-2026). 0 =
            # not driving.
            "vpp_export_mode":           self.store.get("vpp_export_mode", 0),
            "vpp_export_active":         (self.store.get("export_active", False)
                                          if self.store.get("vpp_state", VPP_IDLE) != VPP_IDLE
                                          else False),
        }
        try:
            # Atomic — rewritten every 5 minutes; a crash/power blip mid-write
            # must not truncate the file and silently reset the day's totals.
            _atomic_write_json(path, data)
        except Exception as e:
            self.logger.warning(f"Cannot save accumulators: {e}")
        self._save_home_profile()

    def _load_accumulators(self):
        """Load daily accumulators from disk on startup."""
        path = os.path.join(self._get_data_dir(), "accumulators.json")
        if not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Storm state is restored regardless of day (a warning can span midnight),
            # so a restart during an active warning won't re-send the Pushover.
            if data.get("storm_alerted_level"):
                self.store["storm_alerted_level"] = data.get("storm_alerted_level")
            if data.get("storm_level"):
                self.store["storm_level"] = data.get("storm_level")
            if isinstance(data.get("storm_feed_lost_owed"), str):
                self.store["storm_feed_lost_owed"] = data["storm_feed_lost_owed"]
            self._flux_restore_sale_pause(data.get("flux_sale_paused_at"))
            if data.get("saving_sessions_notified"):
                self.store["saving_sessions_notified"] = list(data["saving_sessions_notified"])[-200:]
            if data.get("saving_sessions_join_refused"):
                self.store["saving_sessions_join_refused"] = \
                    list(data["saving_sessions_join_refused"])[-200:]
            if data.get("saving_sessions_not_our_region"):
                self.store["saving_sessions_not_our_region"] = \
                    list(data["saving_sessions_not_our_region"])[-200:]
            for _k in ("happy_hour_notes_sent", "happy_hour_book_refused",
                       "happy_hour_booked_codes", "happy_hour_confirmed_codes",
                       "happy_hour_dropped_codes"):
                if data.get(_k):
                    self.store[_k] = [str(x) for x in list(data[_k])[-200:]]
            if data.get("unsent_pushes"):
                self.store["unsent_pushes"] = _unsent_pushes.clean(data["unsent_pushes"])
            if isinstance(data.get("happy_hour_used"), dict):
                self.store["happy_hour_used"] = data["happy_hour_used"]
            if isinstance(data.get("day_shapes_announced"), list):
                self.store["day_shapes_announced"] = [
                    int(x) for x in data["day_shapes_announced"]
                    if isinstance(x, int) and 0 <= x <= 6]
            # The warn-once latches come back as SETS, because that is what the
            # three checks that read them expect; JSON can only carry a list, so
            # the conversion has to happen on the way in. Restored WITHOUT
            # re-warning: a fault already reported once has already been reported.
            for _k in ("settlement_warned", "vpp_settled_unpaid_seen",
                       "vpp_email_refusal_seen"):
                if data.get(_k):
                    self.store[_k] = {str(x) for x in list(data[_k])[-200:]}
            if _axle_account.valid_site_id(data.get("axle_site_id")):
                self.store["axle_site_id"] = data["axle_site_id"]
            # Restore a Happy Hour that was mid-window when we stopped. The overrun
            # backstop then ends it on the first tick if the window has since closed.
            if data.get("happy_hour_import_active"):
                self.store["happy_hour_import_active"] = True
                self.store["happy_hour_anchor_kwh"] = data.get("happy_hour_anchor_kwh")
                self.store["happy_hour_battery_anchor_kwh"] = data.get(
                    "happy_hour_battery_anchor_kwh")
                # 5.125.0: the import flag as well. With only the Happy Hour flag
                # back, the verify pass expected Self Consumption and switched the
                # charge off for the rest of the free window, and the Happy Hour
                # branch, seeing its own flag set, never started it again.
                self.store["import_active"] = True
                self.store["import_target_soc"] = float(
                    data.get("happy_hour_target_soc") or 100.0)
                self.store["import_power_w"] = int(
                    _as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000)
            if data.get("happy_hour_free_kwh") is not None:
                self.store["happy_hour_free_kwh"] = data.get("happy_hour_free_kwh", 0.0)
            _ev = data.get("flux_account_evidence")
            if (isinstance(_ev, dict) and type(_ev.get("fetched_at")) in (int, float)
                    and not self.store.get("flux_account_evidence")):
                self.store["flux_account_evidence"] = _ev
            # Restart-critical control state, restored regardless of day.
            # pluginPrefs copies (written by the same paths) are kept as a
            # fallback for installs upgrading from before v5.43 — startup()'s
            # pref rehydration runs after this and only fills gaps.
            _flood = data.get("flood_prev_target_soc")
            if _flood:
                try:
                    self.store["flood_prev_target_soc"] = float(_flood)
                    self.store["export_active"]         = True
                    self.logger.debug(
                        f"Flood pre-drain target {float(_flood):.0f}% restored "
                        f"from accumulators (crash-safe copy)")
                except (TypeError, ValueError):
                    pass
            # Outage state, restored regardless of day — a restart mid-outage
            # must not re-send the 'grid LOST' alert or reset the duration.
            _pcs = data.get("power_cut_started_at")
            if _pcs:
                try:
                    self.store["power_cut_started_at"] = datetime.fromisoformat(_pcs)
                    self.logger.debug(
                        f"Outage-in-progress marker {_pcs} restored from accumulators")
                except (TypeError, ValueError):
                    pass
            if data.get("power_cut_events"):
                self.store["power_cut_events"] = list(data["power_cut_events"])[-100:]
            # Axle VPP window, restored regardless of day (a window can span
            # midnight). Only the raw fields are restored here — the time-based
            # resume/cleanup decision is deferred to _rehydrate_vpp_state() in
            # startup(), where modbus is available for any hardware cleanup.
            _vpp_state = data.get("vpp_state", VPP_IDLE)
            if _vpp_state and _vpp_state != VPP_IDLE:
                _vpp_event = _deserialise_vpp_event(data.get("vpp_event"))
                if _vpp_event is not None:
                    self.store["vpp_state"]            = _vpp_state
                    self.store["vpp_event"]            = _vpp_event
                    self.store["vpp_active"]           = (_vpp_state == VPP_ACTIVE)
                    self.store["vpp_pre_charge_soc"]   = data.get("vpp_pre_charge_soc", 0.0)
                    self.store["vpp_export_start_kwh"] = data.get("vpp_export_start_kwh", 0.0)
                    self.store["vpp_charge_stopped"]   = bool(data.get("vpp_charge_stopped", False))
                    self.store["vpp_cutoff_raised"]    = bool(data.get("vpp_cutoff_raised", False))
                    self.store["vpp_floor_deferred"]   = bool(data.get("vpp_floor_deferred", False))
                    self.store["vpp_flux_carries"]     = bool(data.get("vpp_flux_carries", False))
                    self.store["vpp_is_daytime"]       = bool(data.get("vpp_is_daytime", False))
                    # Restore the live export mode so the first verify holds the
                    # window's REAL mode rather than the 0x06 default (see the
                    # save-side comment). Absent (pre-5.57 file, or not
                    # driving) leaves the default in place.
                    try:
                        _mode = int(data.get("vpp_export_mode", 0))
                    except (TypeError, ValueError):
                        _mode = 0
                    if _mode:
                        self.store["vpp_export_mode"] = _mode
                    if data.get("vpp_export_active"):
                        self.store["export_active"] = True
                    self.logger.debug(
                        f"VPP {_vpp_state} window restored from accumulators (crash-safe copy)")
            _prt = data.get("power_restored_time")
            if _prt and not self.pluginPrefs.get("powerRestoredTime", ""):
                # _resolve_export_lockout reads the PREF — reseed it so the
                # 4h lockout survives a non-graceful stop. It self-expires.
                self.pluginPrefs["powerRestoredTime"]  = _prt
                self.store["power_cut_lockout_active"] = True
            # v5.89.0: the anchor object, restored regardless of day — it carries
            # its own dates and prunes what is stale itself.
            _de = data.get("daily_energy")
            if isinstance(_de, dict):
                self.daily_energy = DailyEnergy.from_dict(_de)
            # Finding 9 (review 06-12-2026): the half-hourly anchors, restored
            # whatever the day and only as a complete, well-formed set: four
            # numeric counters, a numeric battery reading and a time that parses.
            # Anything less and the recorder seeds afresh, as it always did.
            # "hh_anchor_restored" makes the recorder check them against the
            # database once before it builds a row from them.
            _hh    = data.get("hh_anchor_lifetime")
            _hhsoc = data.get("hh_anchor_soc_pct")
            _hhat  = data.get("hh_anchor_at")

            def _is_num(v):
                return type(v) in (int, float)

            try:
                _hh_ok = (isinstance(_hh, dict)
                          and all(_is_num(_hh.get(k))
                                  for k in ("pv", "gridImport", "gridExport", "home"))
                          and all(_is_num(v) for v in _hh.values())
                          and _is_num(_hhsoc)
                          and isinstance(_hhat, str)
                          and datetime.fromisoformat(_hhat) is not None)
            except (TypeError, ValueError):
                _hh_ok = False
            if _hh_ok:
                self.store["hh_anchor_lifetime"] = dict(_hh)
                self.store["hh_anchor_soc_pct"]  = float(_hhsoc)
                self.store["hh_anchor_at"]       = _hhat
                # The moment the anchor was taken (absent in a file saved
                # before it was kept; the recorder then uses the label).
                self.store["hh_anchor_epoch"]    = _finite_or_none(
                    data.get("hh_anchor_epoch"), 3)
                self.store["hh_anchor_restored"] = True
            if isinstance(data.get("energy_yesterday_projection"), dict):
                self.store["energy_yesterday_projection"] = data["energy_yesterday_projection"]
            today = _local_today_str()   # Europe/London, matches the save/midnight basis
            # A file from YESTERDAY is restored as yesterday (review 02-10-2026), so
            # the first tick's midnight task records the day that ended exactly as
            # it would have had the plugin kept running. Skipping it, as before,
            # left today_date at today and the ended day was never recorded:
            # no daily history row, no accuracy sample, no Monday backup.
            try:
                yesterday = (datetime.strptime(today, "%Y-%m-%d").date()
                             - timedelta(days=1)).isoformat()
            except ValueError:
                yesterday = ""
            saved_day = data.get("today_date")
            if saved_day in (today, yesterday) and saved_day:
                restore_day = saved_day
                # Same day (or the day just ended) — restore accumulators and lifetime anchors
                for event_flag in ("had_vpp_today", "had_import_today", "away_seen_today"):
                    self.store[event_flag] = bool(data.get(event_flag, False))
                try:
                    self.store["export_count_today"] = int(data.get("export_count_today", 0) or 0)
                except (TypeError, ValueError):
                    self.store["export_count_today"] = 0
                self.store["pv_daily_kwh"]              = data.get("pv_daily_kwh", 0.0)
                self.store["grid_import_daily_kwh"]     = data.get("grid_import_daily_kwh", 0.0)
                self.store["grid_export_daily_kwh"]     = data.get("grid_export_daily_kwh", 0.0)
                self.store["home_daily_kwh"]            = data.get("home_daily_kwh", 0.0)
                self.store["peak_soc"]                  = data.get("peak_soc", 0.0)
                self.store["min_soc"]                   = data.get("min_soc", 100.0)
                self.store["peak_pv_w"]                 = data.get("peak_pv_w", 0)
                self.store["peak_pv_time"]              = data.get("peak_pv_time", "")
                self.store["today_date"]                = restore_day
                # Restore lifetime anchors so delta computation continues correctly
                self.store["pv_lifetime_start_kwh"]     = data.get("pv_lifetime_start_kwh")
                self.store["import_lifetime_start_kwh"] = data.get("import_lifetime_start_kwh")
                self.store["export_lifetime_start_kwh"] = data.get("export_lifetime_start_kwh")
                self.store["shadow_95_export_foregone_kwh"] = data.get("shadow_95_export_foregone_kwh", 0.0)
                self.store["shadow_95_samples"]             = data.get("shadow_95_samples", 0)
                for _ek in ("battery_charge_daily_kwh", "battery_discharge_daily_kwh",
                            "energy_balance_kwh", "energy_day_partial", "energy_reconcile_warned",
                            "pv_track_date", "pv_track_actual_kwh", "pv_track_forecast_kwh",
                            "pv_track_clipped_min", "pv_track_last_hour",
                            "pv_track_hour_keys"):
                    if _ek in data:
                        self.store[_ek] = data[_ek]
                self.store["energy_implausible_logged"] = self._implausible_latch(
                    data.get("energy_implausible_logged"))
                # Batch H, point 9: only names this plugin itself writes are
                # taken back, so a damaged file cannot mark anything else.
                _awaited = data.get("energy_keys_awaited")
                self.store["energy_keys_awaited"] = sorted(
                    k for k in (_awaited if isinstance(_awaited, (list, tuple)) else ())
                    if k in self.DAY_ENERGY_STORE_KEYS)
                # v5.89.0 upgrade path: a pre-5.89 file has no daily_energy block, but
                # its lifetime anchors ARE today's midnight boundary for three keys.
                # The other three recover from the inverter's own daily counters on
                # the first read (daily_energy.observe, recovery=).
                if not isinstance(_de, dict) and getattr(self, "daily_energy", None) is not None:
                    _seeded = self.daily_energy.migrate_legacy(
                        restore_day, data.get("pv_lifetime_start_kwh"),
                        data.get("import_lifetime_start_kwh"), data.get("export_lifetime_start_kwh"))
                    if _seeded:
                        log(f"[Energy] Midnight anchors for {', '.join(_seeded)} carried over from "
                            f"the pre-5.89 accumulators; house and battery flow recover from the "
                            f"inverter's own daily counters on the first read")
                for _bf_key, _bf_default in (
                    ("bank_first_small_latched",     False),
                    ("bank_first_first_class_kwh",   None),
                    ("bank_first_first_class_small", None),
                    ("bank_first_first_class_local", ""),
                    ("bank_first_promoted_local",    ""),
                    ("bank_first_latched_small_kwh",   None),
                    ("bank_first_latched_small_local", ""),
                    ("bank_first_latch_date",        ""),
                    ("bank_first_blocked_samples",   0),
                    ("bank_first_withheld_kwh",      0.0),
                    ("bank_first_first_block_local", ""),
                    ("bank_first_released_local",    ""),
                    ("bank_first_logged_date",       ""),
                    ("bank_first_release_logged",    False),
                    ("bank_first_minutes_soc_ge_95", 0),
                    ("bank_first_minutes_soc_ge_99", 0),
                    ("bank_first_clip_boundary_min", 0),
                    ("bank_first_arm_minutes",       0),
                    ("bank_first_first_arm_local",   ""),
                    ("bank_first_peak_surplus_kw",   0.0),
                ):
                    self.store[_bf_key] = data.get(_bf_key, _bf_default)
                self.logger.debug("Restored daily accumulators from disk")
        except Exception as e:
            self.logger.warning(f"Cannot load accumulators: {e}")
