#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_tariffs.py
# Description: The tariff, price-band and Octopus rate methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The tariff, price-band and Octopus rate methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 7 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(TariffsMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_tariffs.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class TariffsMixin:
    @staticmethod
    def _rate_str(value):
        """A rate for a device state: blank when there isn't one, never "None".

        `str(d.get(k, ""))` returns the STRING "None" whenever the key exists
        holding None — which is every unmonitored rate — and a control page then
        displays the word None where a price should be. Blank is what the other
        fields on this device already use for absent, so absent reads as absent.
        """
        return "" if value is None else str(value)

    @staticmethod
    def _rates_for_tariff(tariff_key, rates):
        """(today_p, tomorrow_p) for the ACTIVE tariff — the one owner of that choice.

        Extracted in v5.98.1. _build_tariff_data already selected per tariff and
        carried a comment warning that falling through to the Tracker branch
        "would display a price from a tariff we are not on" — and the status log
        line 40 lines away did exactly that, reading monitored["tracker"] whatever
        the tariff was. Caught the first time the Agile override was switched on:
        it printed "today: Nonep" because the Tracker bucket is not filled when
        Tracker is not the active tariff. One intent, one function.
        """
        if tariff_key == TARIFF_FLEXIBLE:
            return rates.get(TARIFF_FLEXIBLE, {}).get("today_p"), None
        if tariff_key == TARIFF_AGILE:
            # Agile has 48 prices a day, so "today's rate" is the slot in force right
            # now (octopus_api fills it). There is no single tomorrow rate.
            return rates.get(TARIFF_AGILE, {}).get("today_p"), None
        if tariff_key in (TARIFF_GO, TARIFF_IGO, TARIFF_FLUX, TARIFF_IFLUX):
            # A TIME-OF-USE tariff has no single "today's rate" either — it has
            # bands. These buckets hold cheap_p / standard_p / peak_p and the
            # local window strings, and NONE of them is called today_p, so the
            # Tracker fall-through below returned None for every one: live on
            # Flux the status line and the tariff device both read "Nonep".
            # The rate in force NOW is the honest answer, the same choice Agile
            # already makes. No tomorrow figure: the bands repeat daily and a
            # second number would only invite the question of which band it is.
            return _tou_rate_now_p(rates.get(tariff_key, {})), None
        if tariff_key != TARIFF_TRACKER:
            # Unknown, or not yet fetched: no price, rather than Tracker's.
            return None, None
        tracker = rates.get(TARIFF_TRACKER, {})
        return tracker.get("today_p"), tracker.get("tomorrow_p")

    @staticmethod
    def _tariff_line_changed(tariff_key, today_rate, last_key, last_rate):
        """Should the status line speak? Lifted out in v5.98.1 so a test can drive it.

        On Agile the price moves every half hour BY DESIGN, so gating on it would
        put 48 lines a day in the event log. The tariff key alone gates it there;
        the live slot price is on the device and the dashboard. Left inline in
        _refresh_rates this was reachable only by a structural assertion, and a
        mutation walked straight through it.
        """
        if tariff_key != last_key:
            return True
        if tariff_key == TARIFF_AGILE:
            return False
        return today_rate != last_rate

    def _build_tariff_data(self):
        """Build a TariffData object from the latest Octopus rates."""
        rates       = self.latest_rates_data
        tariff_info = rates.get("tariff_info", {})
        # UNKNOWN until Octopus has said, never Tracker (5.124.0). Straight after a
        # restart the first plan runs before the first rate refresh, and a Tracker
        # guess made that plan a flat-rate one on a Flux house ("tariff=tracker" in
        # the audit on 17 and 27-Sep-2026). An unknown tariff plans self
        # consumption and buys nothing (_plan_import holds), which is the right
        # thing to do with no prices.
        tariff_key  = tariff_info.get("tariff_key", TARIFF_UNKNOWN)

        tou = rates.get(tariff_key, {})          # cheap window data for Go/Flux/iGo/iFlux
        # A FIXED-BAND TARIFF KEEPS ITS WINDOWS WITHOUT A FETCH (5.132.3). Flux, Go,
        # iGo and iFlux run on the clock, so a rate block that is empty (Octopus not
        # reached since a restart) still has known times. Without them the manager
        # held the grid import with "the cheap window times are not known". Any price
        # already in the block stays; only the missing window is filled from the
        # table, and a window read from live rates is never overridden.
        _fixed = fixed_tou_window(tariff_key)
        if _fixed and not (tou.get("cheap_start") and tou.get("cheap_end")):
            tou = {**tou, **_fixed}
            _note_fixed_window(tariff_key, _fixed)
        today_rate_p, tomorrow_rate_p = self._rates_for_tariff(tariff_key, rates)

        return TariffData(
            tariff_key      = tariff_key,
            today_rate_p    = today_rate_p,
            tomorrow_rate_p = tomorrow_rate_p,
            cheap_start     = tou.get("cheap_start"),
            cheap_end       = tou.get("cheap_end"),
            cheap_rate_p    = tou.get("cheap_p"),
            agile_slots     = rates.get("agile_slots", []),
            day_rate_p      = tou.get("standard_p"),
            peak_start      = tou.get("peak_start"),
            peak_end        = tou.get("peak_end"),
            peak_rate_p     = tou.get("peak_p"),
            tariff_fetched  = bool(tariff_info) and not tariff_info.get("fetch_failed"),
        )

    # ================================================================
    # Octopus Refresh
    # ================================================================

    def _start_octopus_refresh(self):
        """Run one rate refresh on a worker. False while one is still running,
        so the tick tries again rather than stacking refreshes."""
        worker = getattr(self, "_octopus_worker", None)
        if worker is not None and worker.is_alive():
            return False
        worker = threading.Thread(target=self._octopus_refresh_worker,
                                  name="OctopusRefresh", daemon=True)
        self._octopus_worker = worker
        worker.start()
        return True

    def _schedule_octopus_retry(self, failed):
        """5.152.5: after a failed first read, try again in 1 minute, then 2, 4, 8
        and 16, before the usual 30. On 20-Dec-2026 the read straight after a
        reboot ran before the network was up, and the next was 30 minutes away:
        the tariff stayed unknown and the planner held the grid import. The first
        two tries fall inside the manager's 5-minute wait (TARIFF_WAIT_S). Only
        the refresh writes these keys, after every read, so a due retry is always
        replaced by the next one or cleared."""
        with self._state_lock:
            if failed:
                tries = min(int(self.store.get("octopus_retry_n") or 0), 5)
                delay = min(OCTOPUS_RETRY_FIRST_S * (2 ** tries), OCTOPUS_RETRY_MAX_S)
                self.store["octopus_retry_n"]  = tries + 1
                self.store["octopus_retry_at"] = time.time() + delay
            else:
                self.store["octopus_retry_n"]  = 0
                self.store["octopus_retry_at"] = None

    def _octopus_refresh_worker(self):
        try:
            self._refresh_octopus_rates()
        except Exception as exc:                        # noqa: BLE001
            log(f"[Octopus] Rate refresh error: {exc}", level="ERROR")

    def _refresh_octopus_rates(self, force=False):
        """Fetch current tariff rates from Octopus API."""
        if not self.octopus:
            return

        _scheduled = False
        try:
            # A retry skips the client's 2-minute failure wait, or it would read the
            # failure back from that cache and never reach Octopus.
            _retry = bool(self.store.get("octopus_retry_n"))
            tariff_info   = self.octopus.get_current_tariff(force=force, skip_failure_wait=_retry)
            self._schedule_octopus_retry(bool((tariff_info or {}).get("fetch_failed")))
            _scheduled = True
            # A failed read never replaces a good tariff already held (5.152.5): a
            # Configure save builds a new client with an empty cache, and one failed
            # read after it would otherwise start the manager's wait again.
            _prev_ti = (self.latest_rates_data or {}).get("tariff_info") or {}
            if ((tariff_info or {}).get("fetch_failed") and _prev_ti
                    and not _prev_ti.get("fetch_failed")):
                tariff_info = _prev_ti
            monitored     = self.octopus.get_all_monitored_rates(force=force)

            # Keep today's Agile slots while on Tracker for the log-only
            # same-consumption comparison. This is one cached public-rates
            # request, not a tariff change and not an input to current control.
            if bool(self.pluginPrefs.get("solarOverflowShadowEnabled", True)):
                try:
                    monitored["shadow_agile_slots"] = self.octopus.get_agile_rates(
                        _london_today(), force=force)
                except Exception as exc:
                    monitored["shadow_agile_slots"] = []
                    self.logger.debug(f"[Shadow] Agile comparison rates unavailable: {exc!r}")

            fresh = {"tariff_info": tariff_info, **monitored}
            # Carried over until it is recomputed below: the refresh runs on a
            # worker now, and a tick reading the new dict in between must not see
            # no export rate and fall back to the flat 12p. Only a real number is
            # carried — readers do float(get("export_rate_p", 0.0)), so a None
            # would break them.
            _prev_export = (self.latest_rates_data or {}).get("export_rate_p")
            if isinstance(_prev_export, (int, float)):
                fresh["export_rate_p"] = _prev_export
            self.latest_rates_data = fresh
            # The paired Flux schedules. Fetched when the controller is armed —
            # it cannot price a trade without them — AND whenever the ACCOUNT is
            # detected as Flux, even with the controller switched off, because
            # REPORTING needs them too: the export rate written to the dashboard
            # and into every daily history record comes from this schedule, and
            # without it a live Flux house would go on being told its exports
            # earned the old flat Outgoing rate.
            _detected = str((tariff_info or {}).get("detected_key")
                            or (tariff_info or {}).get("tariff_key") or "")
            if self._flux_enabled() or _detected == TARIFF_FLUX:
                self._refresh_flux_rates(force=force)
            # Off Flux nothing else comes back to a day whose price could not be
            # had at midnight.
            if _detected != TARIFF_FLUX:
                try:
                    self._reprice_provisional_days()
                except Exception as exc:                # noqa: BLE001
                    self.logger.debug(f"[Economics] re-pricing failed: {exc!r}")

            # THE EXPORT RATE, PUBLISHED — and published AFTER the schedules it
            # reads. Nothing ever wrote this key, so every consumer (dashboard,
            # manager snapshot, VPP revenue, daily history) fell back to the flat
            # 12p Outgoing rate: correct while the account was on Outgoing, wrong
            # the day it moved to paired Flux. Published BEFORE the fetch, as it
            # first was, the first refresh after every restart still quoted 12p,
            # because the bands it needs had not arrived yet.
            self.latest_rates_data["export_rate_p"] = self._export_rate_now_p()

            self._update_tariff_device(tariff_info, monitored)
            self._write_tariff_schedule_variables(tariff_info, monitored)

            # Log on first fetch or when tariff / rate changes; also in debug mode
            tariff_key = tariff_info.get("tariff_key", "?")
            today_rate, tomorrow_rate = self._rates_for_tariff(tariff_key, monitored)
            with self._state_lock:   # v5.45.0: fetch unlocked, store merge locked
                _changed = self._tariff_line_changed(
                    tariff_key, today_rate,
                    self.store.get("_last_tariff_key"),
                    self.store.get("_last_tariff_rate"))
                if _changed:
                    self.store["_last_tariff_key"]  = tariff_key
                    self.store["_last_tariff_rate"] = today_rate
            if _changed or self.debug:
                _now  = f"{today_rate:.3f}p" if today_rate is not None else "not published"
                if tariff_key == TARIFF_AGILE:
                    _slots = len(monitored.get("agile_slots", []))
                    _tail  = f"now {_now} (this half-hour), {_slots} slots held"
                elif tariff_key != TARIFF_TRACKER:
                    # 5.154.4: only Tracker has ONE price for tomorrow
                    # (_rates_for_tariff). On Flux this line said "tomorrow not
                    # published yet" at 11pm, with tomorrow's prices in hand.
                    _tail  = f"now {_now}" if today_rate is not None else "no price read yet"
                else:
                    _tmrw  = (f"{tomorrow_rate:.3f}p" if tomorrow_rate is not None
                              else "not published yet")
                    _tail  = f"today {_now}, tomorrow {_tmrw}"
                log(
                    f"[Octopus] Tariff: {tariff_info.get('display_name', tariff_key)} "
                    f"({tariff_info.get('product_code', '?')}) - {_tail}"
                )

        except Exception as e:
            log(f"[Octopus] Rate refresh error: {e}", level="ERROR")
            if not _scheduled:
                # The tariff read itself raised: count it as a failed read, so a due
                # retry is pushed on rather than left due for every tick.
                self._schedule_octopus_retry(True)

    def _write_tariff_schedule_variables(self, tariff_info, monitored):
        """Write the rate + slot-JSON Indigo variables consumed by the openmeteo
        battery optimiser, so the plugin is the single source of truth and the
        standalone octopus_tracker_rate.py script can be retired.

        elec_rates_*_json carry the raw Octopus slots [{valid_from, valid_to,
        value_inc_vat}, ...]. Tomorrow's slots aren't published until ~16:00, so the
        tomorrow variable is only overwritten when slots are available — stale is
        softer than empty (the optimiser refuses to plan on an empty list).
        """
        if not self.octopus:
            return
        try:
            sched   = self.octopus.get_active_rate_schedule()
            tracker = (monitored or {}).get("tracker", {}) or {}
            folder  = self._sigenergy_folder_id()
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            today_slots    = sched.get("today_slots") or []
            tomorrow_slots = sched.get("tomorrow_slots") or []
            today_p        = tracker.get("today_p")
            tomorrow_p     = tracker.get("tomorrow_p")

            # TOMORROW IS NEVER YESTERDAY'S TOMORROW (5.132.3). Before ~16:00 Octopus
            # has not published tomorrow, and this variable was then left holding what
            # it was given the day before, i.e. TODAY's bands with today's dates, from
            # midnight onwards (18-Oct-2026). A fixed-band tariff (Flux, Go, iGo,
            # iFlux) repeats every day, so the honest stand-in is today's bands moved
            # one day on, until Octopus publishes the real ones. A price that moves
            # each day (Tracker, Agile) gets no stand-in: it keeps the old behaviour.
            _tkey = str((tariff_info or {}).get("tariff_key") or "")
            if not tomorrow_slots and today_slots and fixed_tou_window(_tkey):
                _carried = carry_slots_forward_one_day(today_slots)
                if _carried:
                    tomorrow_slots = _carried
                    _mark = _london_today().isoformat()
                    if self.store.get("tomorrow_carried_noted") != _mark:
                        self.store["tomorrow_carried_noted"] = _mark
                        log("[Octopus] Tomorrow's rates are not published yet, so "
                            "tomorrow's bands are today's moved on one day until they are.")

            writes = []
            if today_slots:
                writes.append(("elec_rates_today_json", json.dumps(today_slots)))
            if tomorrow_slots:
                writes.append(("elec_rates_tomorrow_json", json.dumps(tomorrow_slots)))
            # today_p None = fetch failure (today's rate always exists once
            # published) — keep the last good numeric value rather than
            # destroying it with a string that breaks float() consumers;
            # tracker_fetch_status carries the failure signal. tomorrow_p None
            # is NORMAL before ~16:00, and "pending" is the truthful value
            # (yesterday's tomorrow-rate would be actively wrong after midnight).
            on_tracker = str((tariff_info or {}).get("tariff_key") or "") == TARIFF_TRACKER
            if on_tracker:
                if today_p is not None:
                    writes.append(("tracker_rate_today", f"{today_p:.2f}"))
                writes.append(("tracker_rate_tomorrow",
                               f"{tomorrow_p:.2f}" if tomorrow_p is not None else "pending"))
                writes.append(("tracker_fetch_status", "OK"))
            else:
                # v5.110.0: off Tracker these two held the last Tracker price for
                # ever (26.21p on the first Flux day), and the morning brief read
                # it out as today's price. "n/a" is not a number, so every float()
                # consumer now sees no price rather than a wrong one.
                writes.append(("tracker_rate_today", "n/a"))
                writes.append(("tracker_rate_tomorrow", "n/a"))
                writes.append(("tracker_fetch_status", "not on Tracker"))
            if sched.get("product_code"):
                writes.append(("tracker_product_code", sched["product_code"]))
            if tariff_info and tariff_info.get("display_name"):
                writes.append(("tracker_product_name", tariff_info["display_name"]))
            writes.append(("tracker_last_updated", now_str))
            # The billed export schedule for today, same slot shape as
            # elec_rates_today_json, when the export side is banded.
            if self._export_tariff_is_banded():
                bounds = self._day_bounds_utc(_local_today_str())
                if bounds is not None:
                    exp_today = []
                    for slot in (self.store.get("flux_export_slots") or []):
                        try:
                            s = datetime.fromisoformat(str(slot["valid_from"]).replace("Z", "+00:00"))
                            e = datetime.fromisoformat(str(slot["valid_to"]).replace("Z", "+00:00"))
                        except (KeyError, TypeError, ValueError):
                            continue
                        if e > bounds[0] and s < bounds[1]:
                            exp_today.append(slot)
                    if exp_today:
                        writes.append(("export_rates_today_json", json.dumps(exp_today)))

            # Each variable by itself (review 06-12-2026): one that could not
            # be written used to end the pass, so every variable after it in the
            # list went stale with it.
            not_written, last_error = [], None
            for name, value in writes:
                try:
                    _write_var(self, name, folder, value)
                except Exception as exc:                        # noqa: BLE001
                    not_written.append(name)
                    last_error = exc
            if not_written:
                log(f"[Octopus] Could not write {_counted(len(not_written), 'tariff variable')} "
                    f"this time: {_join_and(not_written)}. The others were written. "
                    f"The last error was {last_error!r}.", level="WARNING")
            self.logger.debug(
                f"[Octopus] Tariff vars written: today {len(today_slots)} slot(s), "
                f"tomorrow {len(tomorrow_slots)} slot(s)"
            )
        except Exception as exc:
            log(f"[Octopus] Tariff-schedule variable write failed: {exc}", level="WARNING")

    def _update_tariff_device(self, tariff_info, monitored):
        """Push Octopus tariff data to tariffMonitor device."""
        dev = self._find_device("tariffMonitor")
        if not dev:
            return

        active_key = tariff_info.get("tariff_key", TARIFF_UNKNOWN)
        tracker    = monitored.get("tracker",  {})
        go         = monitored.get("go",       {})
        flux       = monitored.get("flux",     {})
        flexible   = monitored.get("flexible", {})

        # v5.98.2: the THIRD site that read the Tracker bucket whatever the tariff.
        # Caught on the live Agile rehearsal, where this device showed rateToday
        # "None" while the Battery Manager beside it correctly showed 18.543.
        active_rate_today, active_rate_tomorrow = self._rates_for_tariff(
            active_key, monitored)

        states = [
            {"key": "tariffActive",        "value": tariff_info.get("display_name", "")},
            {"key": "rateToday",           "value": self._rate_str(active_rate_today)},
            {"key": "rateTomorrow",        "value": self._rate_str(active_rate_tomorrow)},
            {"key": "trackerRateToday",    "value": self._rate_str(tracker.get("today_p"))},
            {"key": "trackerRateTomorrow", "value": self._rate_str(tracker.get("tomorrow_p"))},
            {"key": "goOffPeakRate",       "value": self._rate_str(go.get("cheap_p"))},
            {"key": "goStandardRate",      "value": self._rate_str(go.get("standard_p"))},
            {"key": "goPeakRate",          "value": self._rate_str(go.get("peak_p"))},
            {"key": "fluxOffPeakRate",     "value": self._rate_str(flux.get("cheap_p"))},
            {"key": "fluxStandardRate",    "value": self._rate_str(flux.get("standard_p"))},
            {"key": "fluxPeakRate",        "value": self._rate_str(flux.get("peak_p"))},
            {"key": "flexibleRate",        "value": self._rate_str(flexible.get("today_p"))},
            {"key": "lastUpdate",          "value": datetime.now().strftime("%H:%M:%S")},
        ]
        dev.updateStatesOnServer(states)

    def _live_rates_today_p(self, import_fallback_p, export_fallback_p):
        """(import p, export p) to value TODAY's kWh so far.

        On a banded side that is today's own kWh weighted by band, not the band
        in force at the moment somebody looks. A flat side returns its fallback
        untouched.
        """
        today = _local_today_str()
        imp, _ = self._import_rate_and_basis(today, import_fallback_p)
        exp, _ = self._export_rate_and_basis(today, export_fallback_p)
        return imp, exp

    def _tariff_is_banded(self, side):
        """True when the account's agreement on `side` charges more than one price."""
        evidence = self.store.get("flux_account_evidence") or {}
        side = self._BAND_AGREEMENT.get(side, side)
        key = str((evidence.get(side) or {}).get("tariff_key") or "")
        return key in (TARIFF_FLUX, "iflux")

    def _grid_only_rate_and_basis(self, date_str, import_rate_p):
        """(pence a kWh, basis) for a day with no solar and no battery (5.148.0).

        "weighted" when the day's own half-hourly home use was priced at the
        import price in force in each half hour. Otherwise the day's import
        rate, as every day was valued before: basis "flat" on a tariff with one
        price, where that IS the answer, and "import-rate" on a banded tariff
        whose day could not be weighed (no half-hour record, a gap in the
        published prices, a day before the agreement began). The second is an
        approximation and is labelled as one."""
        try:
            weighted, _reason = self._banded_rate_for_day("home", date_str)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Economics] grid-only weighting skipped: {exc!r}")
            weighted = None
        if weighted is not None:
            return weighted, "weighted"
        return import_rate_p, ("import-rate" if self._tariff_is_banded("home") else "flat")

    def _cheapest_import_rate_p(self, date_str, day_rate_p, is_today):
        """The cheapest import price in force on a local day, in pence, or None.

        On a banded tariff, the lowest price published for that day (with the
        last published day carried forward where it has to be). On a tariff
        with fixed windows, its cheap price. On a tariff with one price a day,
        that price, which is what `day_rate_p` holds. None when the tariff or
        its prices are not known yet: never a guess from the price in force now.
        With half-hourly prices it is the day's lowest half hour, so one given
        away or paid for makes what is in the battery worth nothing, or unknown.
        """
        rates = self.latest_rates_data or {}
        key   = (rates.get("tariff_info") or {}).get("tariff_key", TARIFF_UNKNOWN)
        if self._import_tariff_is_banded():
            bounds = self._day_bounds_utc(date_str)
            if bounds is None:
                return None
            for read in (self._flux_rate_spans, self._flux_planning_spans):
                inside = sorted((s for s in read("flux_import_slots")
                                 if s.start < bounds[1] and s.end > bounds[0]),
                                key=lambda s: s.start)
                reached = bounds[0]
                for span in inside:             # the whole day, or a price is missing
                    if span.start <= reached:
                        reached = max(reached, span.end)
                if inside and reached >= bounds[1]:
                    return min(float(s.p) for s in inside)
        if key in (TARIFF_GO, TARIFF_IGO, TARIFF_FLUX, TARIFF_IFLUX):
            cheap = _finite_or_none((rates.get(key) or {}).get("cheap_p"), 4)
            return cheap if is_today else None
        if key == TARIFF_AGILE:
            tz = _london_tz()
            prices = [p for when, p in (rates.get("agile_slots") or [])
                      if tz is not None and str(when.astimezone(tz).date()) == date_str]
            return min(prices) if prices else None
        if key in (TARIFF_TRACKER, TARIFF_FLEXIBLE):
            return day_rate_p
        return None

    def _past_day_import_spans(self, date_str):
        """The import prices Octopus published for a past day, as spans.

        ([], True) when Octopus answered with none; (None, False) when it could
        not be asked, so the day is tried again. The stored schedule only
        reaches back to yesterday, and a past day is priced at what was
        published for THAT day, never at today's prices."""
        agreement = (self.store.get("flux_account_evidence") or {}).get("import") or {}
        code, tariff = agreement.get("product_code"), agreement.get("tariff_code")
        if not (self.octopus and code and tariff):
            return None, False
        try:
            day = datetime.strptime(date_str, "%Y-%m-%d").date()
            slots = self.octopus._fetch_rate_schedule(code, tariff, day, failed_as_none=True)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Economics] past prices for {date_str}: {exc!r}")
            return None, False
        if slots is None:
            return None, False
        return self._spans_from_slots(slots), True

    def _backfill_grid_only_rates(self, max_days=400):
        """Give past days their grid-only rate, where it can be measured (5.148.0).

        Days recorded before this version carry no grid_only_rate_p, so the
        period tables priced a grid-only day at the import rate. Each such day
        is weighed once, from the half-hour record and the prices Octopus
        published for that day: the stored schedule where it reaches, else that
        day's own schedule asked of Octopus, a few days per price refresh. A
        day that cannot be weighed (before the agreement, no half-hour record,
        nothing published) is left as it is and not asked about again in this
        run; one whose prices could not be fetched is tried again next time.
        Returns how many were set."""
        path = os.path.join(self.data_dir, "daily_history.json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                records = json.load(fh)
        except (OSError, ValueError):
            return 0
        if not isinstance(records, list):
            return 0
        tried = getattr(self, "_grid_only_tried", None)
        if tried is None:
            tried = self._grid_only_tried = set()
        # 1. WORK THE RATES OUT, with no lock held: this part asks Octopus (up to
        # GRID_ONLY_BACKFILL_FETCHES requests of 15 s) and reads the half-hour
        # record. The list read above is only a list of days to look at.
        found = {}                                      # date -> grid-only rate
        fetches = 0
        for rec in reversed(records[-max_days:]):       # newest first: the pages show those
            if not isinstance(rec, dict) or rec.get("grid_only_rate_p") is not None:
                continue
            date_str = str(rec.get("date") or "")
            if not date_str or date_str in tried:
                continue
            try:
                weighted, why = self._banded_rate_for_day("home", date_str)
                if weighted is None and why in ("gap", "no bands"):
                    # The stored prices do not reach this day: ask for its own.
                    if fetches >= self.GRID_ONLY_BACKFILL_FETCHES:
                        continue                        # next refresh
                    fetches += 1
                    spans, answered = self._past_day_import_spans(date_str)
                    if not answered:
                        continue                        # could not ask: try again
                    if spans:
                        weighted, why = self._banded_rate_for_day("home", date_str, spans=spans)
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[Economics] grid-only backfill {date_str}: {exc!r}")
                continue
            tried.add(date_str)
            if weighted is None:
                continue
            found[date_str] = round(float(weighted), 4)
        if not found:
            return 0

        # 2. WRITE THEM, under the history lock, into the file as it stands NOW
        # (review 06-12-2026). This wrote back the list read before the fetches,
        # so a day the midnight task appended in between was lost for good.
        def _apply(fresh):
            done = 0
            for rec in fresh:
                if not isinstance(rec, dict) or rec.get("grid_only_rate_p") is not None:
                    continue
                rate = found.get(str(rec.get("date") or ""))
                if rate is None:
                    continue
                rec["grid_only_rate_p"]     = rate
                rec["grid_only_rate_basis"] = "weighted"
                done += 1
            return done

        try:
            changed = _update_daily_history(path, _apply, write=_atomic_write_json) or 0
        except Exception as exc:                        # noqa: BLE001
            log(f"[Economics] Could not save the grid-only rates: {exc}", level="WARNING")
            return 0
        if changed:
            self.logger.info(
                f"[Economics] {changed} past {'day' if changed == 1 else 'days'} now "
                f"{'has' if changed == 1 else 'have'} a grid-only price worked out half hour by half hour.")
        return changed

    def _import_tariff_is_banded(self):
        """True when the account's import agreement charges more than one price."""
        return self._tariff_is_banded("import")

    def _export_tariff_is_banded(self):
        """True when the account's export agreement pays more than one price.

        Flux and Intelligent Flux do. Outgoing at a flat 12p does not, which is
        why a single number was right for three years and stopped being right
        the day the export agreement changed.
        """
        return self._tariff_is_banded("export")

    def _export_rate_now_p(self):
        """The export price in force right now. ONE owner for that question.

        Order: the account's banded export schedule, then whatever the rate feed
        published, then the flat Outgoing default. The default is the last
        resort and no longer the silent answer — `export_rate_p` was never
        populated anywhere, so every consumer had been quoting 12p regardless of
        what the account was on.
        """
        if self._export_tariff_is_banded():
            band = self._flux_export_band_p()
            if band is not None:
                return band
            # 5.142.0: NOT the "published" value below on a banded tariff. Only
            # this method writes that key (the refresh carries it forward), so
            # falling back to it re-published whatever band was in force at the
            # last good refresh — a 16:00 peak price, say — all night. The last
            # published day carried forward gives the right band for the hour.
            try:
                now = datetime.now(timezone.utc)
                for span in self._flux_planning_spans("flux_export_slots"):
                    if span.start <= now < span.end:
                        return round(float(span.p), 4)
            except Exception as exc:                        # noqa: BLE001
                self.logger.debug(f"[Flux] carried export band unavailable: {exc!r}")
            return DEFAULT_EXPORT_RATE_P
        try:
            published = float((self.latest_rates_data or {}).get("export_rate_p", 0.0))
            if published > 0:
                return published
        except (TypeError, ValueError):
            pass
        return DEFAULT_EXPORT_RATE_P

    def _export_rate_live_p(self):
        """The export price this minute, for anything that shows it or reasons with it.

        The copy in latest_rates_data is written once per rate refresh, every
        half hour, so a reader of that copy quoted the band before for up to
        half an hour after 4pm and 7pm. The answer is local and cheap to work
        out, so the manager's snapshot, the dashboard and the published
        variables ask for it here each time. Never raises: a reader that only
        wants a price must not fail on it."""
        try:
            return float(self._export_rate_now_p())
        except Exception as exc:                            # noqa: BLE001
            self.logger.debug(f"[Tariff] live export price unavailable: {exc!r}")
        try:
            published = float((self.latest_rates_data or {}).get("export_rate_p", 0.0))
            if published > 0:
                return published
        except (TypeError, ValueError):
            pass
        return DEFAULT_EXPORT_RATE_P

    def _import_rate_and_basis(self, date_str, fallback_p):
        """(rate, basis) for one day's imports. Mirror of _export_rate_and_basis."""
        return self._banded_rate_and_basis("import", date_str, fallback_p)

    def _export_rate_and_basis(self, date_str, fallback_p):
        """(rate, basis) for one day's exports. ONE owner for that decision.

        `basis` is "weighted" when the day's own half-hourly exports were priced
        against the published bands, "flat" when a single price genuinely applied
        all day, and **"estimated"** when the tariff IS banded but the weighting
        could not be done — no series, a gap in the bands, or a day before the
        agreement began. That third label matters: calling an unweighted figure
        "flat" on a banded tariff reads as exact, and it is a guess.
        """
        return self._banded_rate_and_basis("export", date_str, fallback_p)

    def _banded_rate_and_basis(self, side, date_str, fallback_p):
        """(rate, basis) for one side of one day.

        Beyond the three labels above, a banded day on which nothing flowed in
        that direction is "time-average": the day's bands averaged by the hours
        each ran. The kWh are zero so the money is unaffected, but a history row
        with no rate at all reads to every consumer as "rate missing".
        """
        try:
            weighted, reason = self._banded_rate_for_day(side, date_str)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Economics] {side} weighting skipped: {exc!r}")
            weighted, reason = None, "error"
        if weighted is not None:
            return weighted, "weighted"
        if not self._tariff_is_banded(side):
            return fallback_p, "flat"
        if reason == "nothing flowed":
            mean = self._band_day_mean_p(side, date_str)
            if mean is not None:
                return mean, "time-average"
        if reason in ("gap", "no bands"):
            # 5.129.2: Octopus has not published this side for the day yet. Weigh
            # it at the last published day's prices (the planner's own figures) and
            # say so; _reprice_provisional_days puts the published figure in its
            # place the day Octopus publishes. "estimated" stays for a day that
            # cannot be priced even that way.
            try:
                carried, _ = self._banded_rate_for_day(
                    side, date_str,
                    spans=self._flux_planning_spans(self._BAND_SIDES[side][0]))
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[Economics] {side} provisional weighting: {exc!r}")
                carried = None
            if carried is not None:
                return carried, "provisional"
        return fallback_p, "estimated"

    def _agreement_started(self, side):
        """When the account's agreement on `side` began, as an aware UTC instant.

        None when unknown — and unknown is not "always". A day before the
        agreement started was billed on the previous tariff.
        """
        raw = str((self.store.get("flux_account_evidence") or {}).get(
            self._BAND_SIDES[side][2]) or "")
        if not raw:
            return None
        try:
            started = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        if started.tzinfo is None:
            return None
        return started.astimezone(timezone.utc)

    def _export_agreement_started(self):
        """When the account's export agreement began, or None."""
        return self._agreement_started("export")

    def _day_bounds_utc(self, date_str):
        """[start, end) of a local day as aware UTC instants, or None."""
        try:
            day = datetime.strptime(str(date_str), "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return None
        a = _london_localise(datetime(day.year, day.month, day.day))
        nxt = day + timedelta(days=1)
        b = _london_localise(datetime(nxt.year, nxt.month, nxt.day))
        if a is None or b is None:
            return None
        return a.astimezone(timezone.utc), b.astimezone(timezone.utc)

    def _day_is_before_agreement(self, side, date_str):
        """True when the day began before the banded agreement did."""
        started = self._agreement_started(side)
        bounds  = self._day_bounds_utc(date_str)
        return bool(started is not None and bounds is not None and bounds[0] < started)

    def _band_day_mean_p(self, side, date_str):
        """The day's bands averaged by how long each ran, or None if not covered."""
        if not self._tariff_is_banded(side) or self._day_is_before_agreement(side, date_str):
            return None
        spans  = self._flux_rate_spans(self._BAND_SIDES[side][0])
        bounds = self._day_bounds_utc(date_str)
        if not spans or bounds is None:
            return None
        priced = self._export_price_over(bounds[0], bounds[1], spans)
        return round(priced, 4) if priced is not None else None

    def _export_rate_for_day_p(self, date_str):
        """A day's exports valued at the bands they were sold in, or None."""
        return self._banded_rate_for_day("export", date_str)[0]

    def _import_rate_for_day_p(self, date_str):
        """A day's imports valued at the bands they were bought in, or None."""
        return self._banded_rate_for_day("import", date_str)[0]

    def _banded_rate_for_day(self, side, date_str, spans=None):
        """(weighted pence, reason). The pence are None whenever the answer would
        not be a measurement, and `reason` says which refusal it was.

        On a banded tariff one daily number is only meaningful weighted by WHEN
        the kWh moved: the same day's export is worth roughly six times as much
        at 17:00 as at 03:00, and import costs more than twice as much.

        REFUSES, rather than approximating, whenever:
          * the tariff on that side is not banded — the caller's flat rate is exact;
          * the day started before the agreement did. The switch to Flux is a
            date: 16 September was billed Tracker and Outgoing and must stay so;
          * any slot that moved energy is not FULLY covered by published bands.
            Averaging the covered subset and calling it weighted is the failure
            this guard exists for;
          * nothing moved in that direction ("nothing flowed").

        Each slot is apportioned across every band it overlaps rather than priced
        at the band its start falls in. The rows are written by a 30-minute tick,
        not on the half hour, so a slot beginning at 15:58 straddles the 16:00
        peak boundary and the two parts are worth very different money.

        `slot_start`/`slot_end` are naive LONDON wall time (`_london_wall_clock()`
        in _log_halfhourly_to_db_impl), so _weigh_day_by_own_record reads them
        back as London times; they are never stamped as UTC.
        """
        if not self._tariff_is_banded(side):
            return None, "not banded"
        slots_key, column, _ = self._BAND_SIDES[side]
        # `spans` is only passed for a provisional figure (5.129.2); the record of
        # money otherwise reads what Octopus published and nothing else.
        if spans is None:
            spans = self._flux_rate_spans(slots_key)
        if not spans:
            return None, "no bands"
        if self._day_bounds_utc(date_str) is None:
            return None, "bad date"
        if self._day_is_before_agreement(side, date_str):
            return None, "before agreement"
        return self._weigh_day_by_own_record(side, date_str, spans)

    def _weigh_day_by_own_record(self, side, date_str, spans):
        """(weighted pence, reason): the plugin's own half-hour record for one day
        and side, each slot priced across `spans`. The second half of
        _banded_rate_for_day, by itself so that a past day can be weighed against
        the prices of the agreement that was in force then (audit of batch E).
        The refusals are the same: no record, an unreadable row, a slot the
        prices do not fully cover, nothing flowed."""
        column  = self._BAND_SIDES[side][1]
        db_path = os.path.join(self.data_dir, "energy_timeseries.db")
        if not os.path.exists(db_path):
            return None, "no series"
        is_today = date_str == _local_today_str()
        # 1. The meter counters as they stood at each clock half hour, where the
        # day has them: every price changes on the hour or the half hour, so each
        # stretch between two readings has one price. 2. Else the half-hour rows,
        # which start at odd minutes and have to be shared out by time.
        segments = self._money_reading_segments(side, date_str, is_today)
        if segments is None:
            segments, why = self._halfhour_row_segments(column, date_str, is_today)
            if segments is None:
                return None, why

        total_kwh = 0.0
        total_p   = 0.0
        for a, b, value, at_middle in segments:
            if value <= 0 or b <= a:
                continue
            if at_middle:
                # Read a little after the half hour: the price is the one in
                # force for nearly all of it, the one at its middle.
                middle = a + (b - a) / 2
                priced = next((float(s.p) for s in spans if s.start <= middle < s.end), None)
            else:
                priced = self._export_price_over(a, b, spans)
            if priced is None:
                return None, "gap"   # PARTIAL COVERAGE — refuse the whole day
            total_kwh += value
            total_p   += value * priced
        if total_kwh <= 0:
            return None, "nothing flowed"
        return round(total_p / total_kwh, 4), "weighted"

    # A reading this soon after London midnight stands for midnight itself.
    MONEY_READING_EDGE_S = 300
    # A stretch shorter than this is one half hour, priced at its middle.
    MONEY_READING_ONE_PRICE_S = 35 * 60
    _MONEY_COUNTERS = {"grid_import_kwh": "gridImport", "grid_export_kwh": "gridExport",
                       "home_kwh": "home"}

    def _money_segments_from(self, points):
        """[(start, end, kWh, price at the middle)] between successive
        (epoch, counter) readings."""
        out = []
        for (t0, v0), (t1, v1) in zip(points, points[1:]):
            out.append((datetime.fromtimestamp(t0, timezone.utc),
                        datetime.fromtimestamp(t1, timezone.utc),
                        v1 - v0, t1 - t0 < self.MONEY_READING_ONE_PRICE_S))
        return out

    def _money_reading_segments(self, side, date_str, is_today):
        """One day from the money_readings table, or None when the table cannot
        answer for the whole of it: no reading at the start (or, for a finished
        day, at the end), or a counter that went backwards."""
        column = self._BAND_SIDES[side][1]
        field  = {"grid_import_kwh": "grid_import", "grid_export_kwh": "grid_export",
                  "home_kwh": "home"}[column]
        bounds = self._day_bounds_utc(date_str)
        if bounds is None:
            return None
        first, last = bounds[0].timestamp(), bounds[1].timestamp()
        edge = self.MONEY_READING_EDGE_S
        con = None
        try:
            con = sqlite3.connect(os.path.join(self.data_dir, "energy_timeseries.db"),
                                  timeout=5.0)
            points = con.execute(
                f"SELECT read_at, {field} FROM money_readings "
                f"WHERE read_at >= ? AND read_at <= ? ORDER BY read_at",
                (first, last + edge)).fetchall()
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Economics] meter readings for {date_str}: {exc!r}")
            return None
        finally:
            if con is not None:
                con.close()
        # The first reading after the next midnight closes the day; any later
        # one belongs to the day after.
        ending = next((i for i, p in enumerate(points) if p[0] >= last), None)
        if ending is not None:
            points = points[:ending + 1]
        if not points or points[0][0] > first + edge:
            return None
        if not is_today and ending is None:
            return None
        if any(v is None for _t, v in points):
            return None
        if is_today:
            now = self._live_counter(self._MONEY_COUNTERS[column])
            if now is not None and now[0] > points[-1][0]:
                points = points + [now]
        if any(b[1] < a[1] - 0.01 for a, b in zip(points, points[1:])):
            return None
        return self._money_segments_from(points)

    def _live_counter(self, key):
        """(epoch, kWh) of a lifetime counter's latest reading, or None."""
        entry = (getattr(getattr(self, "daily_energy", None), "latest", None) or {}).get(key)
        try:
            return float(entry["read_at"]), float(entry["kwh"])
        except (KeyError, TypeError, ValueError):
            return None

    def _halfhour_row_segments(self, column, date_str, is_today):
        """(segments, "") from the half-hour rows, or (None, why). Today's gets
        the part no row has been written for yet, up to the latest reading."""
        db_path = os.path.join(self.data_dir, "energy_timeseries.db")
        con = None
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            # `column` comes from the fixed _BAND_SIDES table, never from input.
            rows = con.execute(
                f"""SELECT slot_start, slot_end, {column}
                      FROM halfhourly
                     WHERE slot_start >= ? AND slot_start < ?
                       AND {column} > 0""",
                (f"{date_str}T00:00:00", f"{date_str}T23:59:59"),
            ).fetchall()
            newest = None
            if is_today:
                newest = con.execute("SELECT MAX(slot_end) FROM halfhourly WHERE slot_start >= ?",
                                     (f"{date_str}T00:00:00",)).fetchone()[0]
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Flux] weighting unavailable: {exc!r}")
            return None, "no series"
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

        segments = []
        for slot_start, slot_end, kwh in rows:
            try:
                value = float(kwh)
                a = _london_localise(datetime.strptime(str(slot_start),
                                                       "%Y-%m-%dT%H:%M:%S"))
                b = _london_localise(datetime.strptime(str(slot_end),
                                                       "%Y-%m-%dT%H:%M:%S"))
            except (TypeError, ValueError):
                return None, "gap"   # an unreadable row is a gap, not a nothing
            if a is None or b is None:
                return None, "gap"
            segments.append((a.astimezone(timezone.utc), b.astimezone(timezone.utc),
                             value, False))
        if is_today:
            open_part = self._open_halfhour_segment(column, date_str, newest)
            if open_part is not None:
                segments.append(open_part)
        return segments, ""

    def _open_halfhour_segment(self, column, date_str, newest_row_end):
        """What has flowed since the last half-hour row's marker, or None."""
        key = self._MONEY_COUNTERS[column]
        now = self._live_counter(key)
        bounds = self._day_bounds_utc(date_str)
        if now is None or bounds is None:
            return None
        try:
            start = float(self.store["hh_anchor_epoch"])
            was   = float(self.store["hh_anchor_lifetime"][key])
        except (KeyError, TypeError, ValueError):
            return None
        # A marker saved before the newest row was written would count that row's
        # energy a second time.
        if str(newest_row_end or "") > str(self.store.get("hh_anchor_at") or ""):
            return None
        if start < bounds[0].timestamp() or now[0] <= start or now[1] <= was:
            return None
        return (datetime.fromtimestamp(start, timezone.utc),
                datetime.fromtimestamp(now[0], timezone.utc), now[1] - was, False)

    # ------------------------------------------------------------------
    # Settled days priced from Octopus's own half hours
    # ------------------------------------------------------------------
    def _past_day_export_spans(self, date_str):
        """The export prices of the account's agreement for one day, or None."""
        agreement = (self.store.get("flux_account_evidence") or {}).get("export") or {}
        code, tariff = agreement.get("product_code"), agreement.get("tariff_code")
        if not (self.octopus and code and tariff):
            return None
        try:
            day = datetime.strptime(date_str, "%Y-%m-%d").date()
            slots = self.octopus._fetch_rate_schedule(code, tariff, day, failed_as_none=True)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Economics] export prices for {date_str}: {exc!r}")
            return None
        return self._spans_from_slots(slots) if slots else None

    def _metered_rate_p(self, side, date_str, readings):
        """Pence a kWh for one finished day: each of Octopus's half-hour readings
        at the price of its own half hour. None on a tariff with one price, for a
        day before the agreement, and when the prices are not known or nothing
        flowed. Never a part day."""
        if (not readings or _flux_strategy is None or not self.octopus
                or not self._tariff_is_banded(side)
                or self._day_is_before_agreement(side, date_str)):
            return None
        try:
            if side == "import":
                prices = self.octopus.get_import_prices_for_day(date_str)
                spans = [_flux_strategy.RateSpan(start=a, end=b, p=float(p))
                         for a, b, p in (prices or [])]
            else:
                spans = self._past_day_export_spans(date_str)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Economics] {side} prices for {date_str}: {exc!r}")
            return None
        if not spans:
            return None
        total_kwh = total_p = 0.0
        for a, b, kwh in readings:
            if kwh <= 0:
                continue
            priced = self._export_price_over(a, b, spans)
            if priced is None:
                return None
            total_kwh += kwh
            total_p   += kwh * priced
        return round(total_p / total_kwh, 4) if total_kwh > 0 else None

    def _export_day_readings(self, date_str):
        """Octopus's export readings for a day, only where they would be priced."""
        if not (self.octopus and self.export_mpan and self.export_serial
                and self._tariff_is_banded("export")):
            return None
        return self.octopus.get_export_kwh_for_date(date_str, self.export_mpan,
                                                    self.export_serial)

    SETTLED_PRICING_DAYS = 120

    def _price_settled_days_from_readings(self):
        """Days settled on the plugin's own half-hour record, priced again from
        Octopus's half hours, newest first and a few in each run."""
        if not self.octopus or not self._tariff_is_banded("import"):
            return 0
        path = os.path.join(self.data_dir, "daily_history.json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                records = json.load(fh)
            oldest = (datetime.strptime(_local_today_str(), "%Y-%m-%d")
                      - timedelta(days=self.SETTLED_PRICING_DAYS)).strftime("%Y-%m-%d")
        except (OSError, ValueError):
            return 0
        if not isinstance(records, list):
            return 0
        asked = getattr(self, "_metered_asked", None)
        if asked is None:
            asked = self._metered_asked = {}
        found, tries = {}, 0
        # An export rate is only worth asking about where there is a meter to read.
        has_export = bool(self.export_mpan and self.export_serial
                          and self._tariff_is_banded("export"))
        for rec in sorted((r for r in records if isinstance(r, dict) and r.get("cost_settled")),
                          key=lambda r: str(r.get("date") or ""), reverse=True):
            date_str = str(rec.get("date") or "")
            if date_str < oldest or tries >= self.AGREEMENT_PRICE_DAYS_PER_RUN:
                break
            if not (rec.get("import_rate_basis") == "weighted"
                    or (has_export and rec.get("export_rate_basis") == "weighted")):
                continue
            if self._day_is_before_agreement("import", date_str):
                break
            last = asked.get(date_str)
            now  = time.monotonic()
            if last is not None and now - last < self.AGREEMENT_PRICE_RETRY_S:
                continue
            asked[date_str] = now
            tries += 1
            try:
                fields = self._econ._metered_fields_for_settled(date_str, rec)
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[Economics] metered price for {date_str}: {exc!r}")
                continue
            if fields:
                found[date_str] = fields
        if not found:
            return 0

        def _apply(fresh):
            done = 0
            for rec in fresh:
                if not isinstance(rec, dict) or not rec.get("cost_settled"):
                    continue
                fields = found.get(str(rec.get("date") or ""))
                if not fields:
                    continue
                changed = {k: v for k, v in fields.items() if rec.get(k) != v}
                if changed:
                    rec.update(changed)
                    self._resettle_day_money(rec)
                    done += 1
            return done

        try:
            done = _update_daily_history(path, _apply, write=_atomic_write_json) or 0
        except Exception as exc:                        # noqa: BLE001
            log(f"[Economics] Could not save the re-priced days: {exc}", level="WARNING")
            return 0
        if done:
            log(f"[Economics] {done} settled {'day' if done == 1 else 'days'} now priced "
                f"from Octopus's own half-hour readings.")
        return done

    def _agreement_rate_for_day(self, date_str, rec):
        """(pence, basis, how) for a past day's IMPORTS, priced on the agreement
        that was in force on that day; (None, "", why) when it cannot be done.

        For a day recorded "estimated" with no import price that the ordinary
        weighing will never clear (audit of batch E, 06-12-2026): the last day on
        the tariff before this one, which is "before agreement" for ever, and a
        day whose half-hour record is missing. Such a day stayed unpriced and
        unsettled, though Octopus knows both what it charged and when the
        energy was used.

        ASKS OCTOPUS, so the caller holds no lock. In order:
          1. the prices of the agreement in force that day. One price all day is
             the answer by itself (basis "agreement");
          2. several prices: the plugin's own half-hour record weighed against
             them (basis "agreement");
          3. no usable record of our own: Octopus's own half-hourly readings for
             the day, the ones the bill is worked out from, weighed the same way
             (basis "agreement-metered"). None until all of them have arrived.
        A day the row says imported nothing is the bands averaged by the hours
        each ran ("time-average"), as on any other day. Anything else stays
        unknown: never a part day, never one band for the whole day, never 0.
        """
        if not self.octopus or _flux_strategy is None:
            return None, "", "no Octopus client"
        try:
            prices = self.octopus.get_import_prices_for_day(date_str)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Economics] agreement prices for {date_str}: {exc!r}")
            prices = None
        if not prices:
            return None, "", "the prices for that day are not known"
        try:
            spans = [_flux_strategy.RateSpan(start=a, end=b, p=float(p))
                     for a, b, p in prices]
        except (TypeError, ValueError):
            return None, "", "the prices for that day could not be read"
        if len({round(span.p, 4) for span in spans}) == 1:
            return round(spans[0].p, 4), "agreement", "one price"

        try:
            weighted, reason = self._weigh_day_by_own_record("import", date_str, spans)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Economics] agreement weighing {date_str}: {exc!r}")
            weighted, reason = None, "error"
        if weighted is not None:
            return weighted, "agreement", "own record"
        try:
            imported = float((rec or {}).get("grid_import_kwh"))
        except (TypeError, ValueError):
            imported = None
        if reason == "nothing flowed" and imported is not None and imported <= 0:
            bounds = self._day_bounds_utc(date_str)
            mean   = (self._export_price_over(bounds[0], bounds[1], spans)
                      if bounds is not None else None)
            if mean is not None:
                return round(mean, 4), "time-average", "nothing imported"

        try:
            readings = self.octopus.get_import_halfhours_for_date(date_str)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Economics] metered half hours for {date_str}: {exc!r}")
            readings = None
        if not readings:
            return None, "", "Octopus's half-hour readings for that day are not all in"
        total_kwh = 0.0
        total_p   = 0.0
        for a, b, kwh in readings:
            if kwh <= 0:
                continue
            priced = self._export_price_over(a, b, spans)
            if priced is None:
                return None, "", "a half hour falls outside the prices for that day"
            total_kwh += kwh
            total_p   += kwh * priced
        if total_kwh <= 0:
            bounds = self._day_bounds_utc(date_str)
            mean   = (self._export_price_over(bounds[0], bounds[1], spans)
                      if bounds is not None else None)
            if mean is None:
                return None, "", "nothing was imported and the day's prices do not cover it"
            return round(mean, 4), "time-average", "nothing imported"
        return round(total_p / total_kwh, 4), "agreement-metered", "Octopus readings"

    def _agreement_pricing_due(self, date_str):
        """True when Octopus may be asked about this day now; marks it asked.

        A day that cannot be priced this way is asked about again only after
        AGREEMENT_PRICE_RETRY_S, and at most AGREEMENT_PRICE_DAYS_PER_RUN days
        are asked about in one run: the caller runs at every price refresh, and
        each day costs up to two requests.
        """
        asked = getattr(self, "_agreement_price_asked", None)
        if asked is None:
            asked = self._agreement_price_asked = {}
        now  = time.monotonic()
        last = asked.get(date_str)
        if last is not None and now - last < self.AGREEMENT_PRICE_RETRY_S:
            return False
        asked[date_str] = now
        return True

    def _reprice_provisional_days(self, max_days=62):
        """Put the published price in place of a provisional one (5.129.2).

        A day recorded while Octopus had not published one side of the Flux prices
        was valued at the last published day's prices and marked "provisional".
        Once the published schedule covers it, the day is weighed again exactly as
        any other day, its rate and basis replaced, and — if the whole-house cost
        had already been settled on the provisional rate — the settled money worked
        out again from the same kWh and bill, so the tables carry the real figure.
        A day still not covered is left as it is and tried on the next refresh.
        """
        path = os.path.join(self.data_dir, "daily_history.json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                records = json.load(fh)
        except (OSError, ValueError):
            return 0
        if not isinstance(records, list):
            return 0
        # 1. WEIGH THE DAYS, with no lock held (the half-hour record is read here,
        # and Octopus is asked about a day only it can price).
        found = []        # (date, side, rate key, basis key, new rate, basis, how)
        asked = 0
        for rec in records[-max_days:]:
            if not isinstance(rec, dict):
                continue
            date_str = str(rec.get("date") or "")
            for side, (rate_key, basis_key) in self._RATE_FIELDS.items():
                if not self._awaits_a_published_price(rec, rate_key, basis_key):
                    continue
                try:
                    weighted, _why = self._banded_rate_for_day(side, date_str)
                except Exception as exc:                # noqa: BLE001
                    self.logger.debug(f"[Economics] re-pricing {date_str}: {exc!r}")
                    weighted = None
                basis, how = "weighted", "own record"
                # Audit of batch E: an import day with NO price that our own
                # weighing cannot clear is priced on the agreement in force that
                # day. Not a provisional day: that one carries a figure, and
                # settles on it.
                if (weighted is None and side == "import"
                        and rec.get(basis_key) == "estimated"
                        and asked < self.AGREEMENT_PRICE_DAYS_PER_RUN
                        and self._agreement_pricing_due(date_str)):
                    asked += 1
                    try:
                        weighted, basis, how = self._agreement_rate_for_day(date_str, rec)
                    except Exception as exc:            # noqa: BLE001
                        self.logger.debug(f"[Economics] agreement pricing {date_str}: {exc!r}")
                        weighted = None
                    if weighted is None:
                        self.logger.debug(f"[Economics] {date_str} still has no import "
                                          f"price: {how}")
                if weighted is None:
                    continue
                found.append((date_str, side, rate_key, basis_key,
                              round(float(weighted), 4), basis, how))
        if not found:
            return 0

        # 2. WRITE THEM, under the history lock, into the file as it stands NOW
        # (review 06-12-2026): a row is changed only if it is still provisional,
        # and the settled money is worked out again from the fresh row, so a day
        # appended or settled since the read above is kept as it is.
        done = []           # (date, side, new rate, old rate, basis, how)

        def _apply(fresh):
            for date_str, side, rate_key, basis_key, weighted, basis, how in found:
                for rec in fresh:
                    if not isinstance(rec, dict) or str(rec.get("date") or "") != date_str:
                        continue
                    if not self._awaits_a_published_price(rec, rate_key, basis_key):
                        continue
                    old = rec.get(rate_key)
                    if rec.get(basis_key) == "provisional":
                        rec[f"{rate_key}_provisional"] = old
                    rec[rate_key]  = weighted
                    rec[basis_key] = basis
                    self._resettle_day_money(rec)
                    done.append((date_str, side, weighted, old, basis, how))
            return len(done)

        try:
            changed = _update_daily_history(path, _apply, write=_atomic_write_json) or 0
        except Exception as exc:                        # noqa: BLE001
            log(f"[Economics] Could not save the re-priced days: {exc}", level="WARNING")
            return 0
        for date_str, side, weighted, old, basis, how in done:
            try:
                shown = datetime.strptime(date_str, "%Y-%m-%d")
                shown = f"{shown.day} {shown:%B}"
            except ValueError:
                shown = date_str
            if basis != "weighted":
                # Priced on the agreement in force that day (audit of batch E).
                source = {
                    "one price":        "the single price of the tariff the account was "
                                        "on that day",
                    "own record":       "the prices of the tariff the account was on that "
                                        "day, weighed by the plugin's own half-hour record",
                    "Octopus readings": "the prices of the tariff the account was on that "
                                        "day, weighed by Octopus's own half-hour readings",
                    "nothing imported": "the prices of the tariff the account was on that "
                                        "day, averaged by the hours each ran, because "
                                        "nothing was imported",
                }.get(how, "the prices of the tariff the account was on that day")
                log(f"[Economics] {shown} now has an {side} price: {float(weighted):.2f}p "
                    f"a kWh, from {source}. It was recorded with no price because the "
                    f"day could not be weighed at the time. Its import cost now counts "
                    f"in the week, month and year totals.")
            elif old is None:
                log(f"[Economics] {shown} now has an {side} price: {float(weighted):.2f}p "
                    f"a kWh, weighed from its half-hour record. It was recorded with "
                    f"no price because that record was missing at the time.")
            else:
                log(f"[Economics] {shown} re-priced at the {side} prices Octopus has now "
                    f"published: {float(weighted):.2f}p a kWh, in place of the provisional "
                    f"{float(old):.2f}p.")
        return changed

    @staticmethod
    def _awaits_a_published_price(rec, rate_key, basis_key):
        """True for a history row whose rate on one side should be weighed again.

        A "provisional" day was valued at the last published day's prices. An
        "estimated" day with no rate at all could not be weighed when it was
        recorded (no half-hour record); it is tried again so that it gets a
        price of its own, where the cost settle would otherwise have had only
        the ledger's single band to give it. An estimate that does carry a
        figure stands."""
        basis = rec.get(basis_key)
        if basis == "provisional":
            return True
        if basis != "estimated":
            return False
        try:
            float(rec.get(rate_key))
        except (TypeError, ValueError):
            return True
        return False

    @staticmethod
    def _export_price_over(a, b, spans):
        """Time-weighted export price across [a, b), or None if not fully covered.

        None is the important half: a slot only partly inside a published
        schedule cannot be priced, and pricing the part that is covered would
        report an average of a different period from the one asked about.
        """
        total_seconds = (b - a).total_seconds()
        if total_seconds <= 0:
            return None
        covered = 0.0
        value   = 0.0
        for span in spans:
            start = max(a, span.start)
            end   = min(b, span.end)
            overlap = (end - start).total_seconds()
            if overlap > 0:
                covered += overlap
                value   += float(span.p) * overlap
        # A second of slack for boundary arithmetic; anything more is a real gap.
        if covered < total_seconds - 1.0:
            return None
        return value / covered

    @staticmethod
    def _spans_from_slots(slots):
        """Octopus rate slots as spans. One reader for the stored schedule and
        for a past day's schedule fetched to price it (5.148.0)."""
        spans = []
        for slot in (slots or []):
            try:
                start = datetime.fromisoformat(str(slot["valid_from"]).replace("Z", "+00:00"))
                raw_to = slot.get("valid_to")
                if not raw_to:
                    continue            # open-ended: a flat tariff, not Flux
                end = datetime.fromisoformat(str(raw_to).replace("Z", "+00:00"))
                p   = float(slot["value_inc_vat"])
            except (KeyError, TypeError, ValueError):
                continue
            spans.append(_flux_strategy.RateSpan(start=start, end=end, p=p))
        return spans

    def _refresh_flux_rates(self, force=False):
        """Fetch the paired Flux import and export schedules, and the ACCOUNT's
        export agreement.

        Today and tomorrow both, because every decision looks forward to the next
        02:00 and the planner requires contiguous price coverage to that point.
        Last-good data and its timestamp are only replaced on success.

        The export side is new: nothing in this plugin has ever fetched an export
        tariff, because `export_rate_p` has always fallen back to the flat 12p
        Outgoing rate. On Flux that would price every sale wrongly.
        """
        if not self.octopus or _flux_strategy is None:
            return

        # EVERY STORE WRITE BELOW IS MADE UNDER _state_lock (review 06-12-2026).
        # This runs on the Octopus worker, or on Indigo's thread from a menu, and
        # wrote the evidence, the two schedules and the stamp as separate
        # unlocked assignments, so the supervisor (which reads them under the
        # lock) could see new import prices beside old export ones for a tick.
        # The network calls stay outside the lock: fetch unlocked, merge locked.
        def _problem(text):
            with self._state_lock:
                self.store["flux_rates_problem"] = text

        try:
            # FAIL CLOSED. A failed account read CLEARS the evidence rather than
            # leaving the last one standing: keeping stale proof while stamping
            # fresh public prices is exactly how a house that had left Flux would
            # go on trading it.
            evidence = self.octopus.get_account_agreements(force=force)
            if not evidence:
                # A FAILED READ KEEPS THE LAST PROOF UNTIL ITS OWN AGE RUNS OUT
                # (CliveS, review 02-10-2026). Wiping it turned one Octopus
                # timeout into Flux control switched off until the next good read:
                # 19:06-19:36 on 1 Oct after a restart. The old worry above was
                # stale proof kept alive by something else succeeding; the proof
                # now carries its own fetched_at, which _flux_tariff_verified
                # holds to FLUX_ACCOUNT_EVIDENCE_MAX_AGE_S, and nothing here
                # re-stamps it or the prices. A read that SUCCEEDS and says the
                # house is not on Flux still replaces it at once.
                _problem("the account's agreements could not be read this time; the last "
                         "proof stands until it is too old")
                return
            # The proof is published at once, ahead of the prices: a read that
            # says the house has left Flux must not wait for six rate fetches.
            with self._state_lock:
                self.store["flux_account_evidence"] = evidence
            imp_agreement = evidence.get("import") or {}
            exp_agreement = evidence.get("export") or {}
            # THE BILLED PRODUCT, never a probe. `_probe_product_by_prefix`
            # returns the most recently LAUNCHED matching product, which on a
            # re-versioned tariff is not the one this house is on — so the rates
            # would come from a product nobody is billed for. No probe and no
            # fallback may arm trading.
            imp_code   = imp_agreement.get("product_code")
            exp_code   = exp_agreement.get("product_code")
            imp_tariff = imp_agreement.get("tariff_code")
            exp_tariff = exp_agreement.get("tariff_code")
            if not (imp_code and exp_code and imp_tariff and exp_tariff):
                _problem("the account's own Flux import and export products could not both "
                         "be identified, and no probed product may stand in for them")
                return
            # YESTERDAY, today and tomorrow. Yesterday is not optional: the
            # daily history is written just after midnight for the day that has
            # just ENDED, and without its bands that write cannot be weighted —
            # it would silently fall back to a flat rate every single night.
            #
            # 5.141.0: ALL SIX FETCHES OR NOTHING. A single failed day (a timeout, the
            # rate-limit guard) used to come back as [] and be stitched in with the
            # other days, so the stored schedule had a hole where today should be,
            # flux_rates_at was re-stamped as fresh, and Flux refused to plan until
            # the next good refresh. A failure now keeps the last good schedule and
            # its own timestamp. A day Octopus answers with no slots is not a
            # failure: that is the unpublished-side case _flux_planning_spans
            # carries forward.
            today = _london_today()
            imp, exp, failed = [], [], []
            for day in (today - timedelta(days=1), today, today + timedelta(days=1)):
                for side, code, tariff, into in (("import", imp_code, imp_tariff, imp),
                                                 ("export", exp_code, exp_tariff, exp)):
                    got = self.octopus._fetch_rate_schedule(code, tariff, day,
                                                            failed_as_none=True)
                    if got is None:
                        failed.append(f"{side} {day.isoformat()}")
                    else:
                        into.extend(got)
            if failed:
                problem = ("the Flux rate fetch failed for " + ", ".join(failed)
                           + "; keeping the last good schedule")
                if self.store.get("flux_rates_problem") != problem:
                    log(f"[Flux] {problem[0].upper()}{problem[1:]}", level="WARNING")
                _problem(problem)
                return
            if not imp or not exp:
                _problem("the Flux rate schedules came back empty")
                return
            # Both schedules, the stamp and the cleared problem in ONE step.
            with self._state_lock:
                self.store["flux_import_slots"]  = imp
                self.store["flux_export_slots"]  = exp
                self.store["flux_rates_at"]      = time.time()
                self.store["flux_rates_problem"] = ""
            # 5.129.2: a day valued on carried prices gets the published ones now.
            try:
                self._reprice_provisional_days()
                self._price_settled_days_from_readings()
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[Economics] provisional re-pricing failed: {exc!r}")
            try:
                self._backfill_grid_only_rates()
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[Economics] grid-only backfill failed: {exc!r}")
        except Exception as exc:                        # noqa: BLE001
            _problem(f"{type(exc).__name__}: {exc}")
            self.logger.debug(f"[Flux] rate refresh failed: {exc!r}")

    def _log_tariff_override_setting(self):
        """Say loudly, at startup and on every prefs save, that a tariff is being forced.

        An override that is quietly left on is worse than no override at all: the
        planner would keep making decisions for a tariff the house is not on, and
        nothing in the log would say so. Announcing it on every prefs save and every
        start is what makes the armed state observable.
        """
        try:
            forced = (self.pluginPrefs.get("tariffOverride") or "").strip().lower()
            if forced in ("", "auto", "none"):
                return
            log(f"[Octopus] TARIFF OVERRIDE IS ON - the plugin is planning as though the "
                f"house were on '{forced}'. This is a rehearsal setting: it does not "
                f"change what Octopus bills, and it should be set back to Automatic once "
                f"the real tariff matches. Plugins -> Sigenergy Manager -> Configure.",
                level="WARNING")
        except Exception as exc:
            self.logger.debug(f"[Octopus] override announcement skipped: {exc!r}")
