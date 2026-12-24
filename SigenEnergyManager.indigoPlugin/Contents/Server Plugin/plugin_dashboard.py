#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_dashboard.py
# Description: The web dashboard and status-page methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The web dashboard and status-page methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 5 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(DashboardMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_dashboard.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class DashboardMixin:
    # ------------------------------------------------------------------ #
    # Web dashboard data provider                                          #
    # ------------------------------------------------------------------ #

    def get_dashboard_data(self):
        """Return a dict of live system data for the web dashboard /api/status.

        Built on the web server's thread, so nothing here may wait on Octopus:
        the account ledger is read from what is already held (the plugin's own
        thread refreshes it). A fault is raised to the caller, which is the web
        server, and that answers HTTP 500. Until the 06-12-2026 review it came back as a
        good answer holding only an error, which the Dashboards plugin's proxy
        kept and served as if it were data.
        """
        _was = _octopus_memory_only(True)
        try:
            # v5.45.0: millisecond snapshot under the lock, then the whole
            # payload builds lock-free from consistent local copies — handler
            # threads used to read store live (torn composite reads
            # possible around the midnight counter reset).
            #
            # v5.111.8: and never QUEUE for that snapshot behind a control
            # cycle. _evaluate_manager holds the lock across its Modbus writes
            # (8-16 s), so every request that arrived meanwhile waited it out -
            # 131 of 133 Dashboards "status fetch failed: timed out" lines in
            # eight days sat within 30 s of a battery command. Wait up to
            # DASHBOARD_LOCK_WAIT_S; if the lock is still busy, answer from the
            # last snapshot taken, dated by when it was taken. With no snapshot
            # yet (first request after start) wait as before.
            snap = None
            got = self._state_lock.acquire(timeout=DASHBOARD_LOCK_WAIT_S)
            if not got:
                cached = getattr(self, "_dash_snapshot", None)
                if cached is not None:
                    snap_ts, snap = cached
                else:
                    self._state_lock.acquire()
                    got = True
            if got:
                try:
                    snap_ts = time.time()
                    snap = (dict(self.store),
                            self.latest_inverter_data or {},
                            self.latest_forecast_data or {},
                            self.latest_rates_data    or {},
                            self.latest_decision)
                    self._dash_snapshot = (snap_ts, snap)
                finally:
                    self._state_lock.release()
            store, inv, fcast, rates, dec = snap
            _alarm_reading = _sigen_alarms.decode(inv)
            # The same standing set the device shows: names read now plus those a
            # word that was not read cannot judge (carried from the alarm record).
            _alarm_prev  = getattr(getattr(self, "_alarm_watch", None), "names", None)
            _alarm_names = (None if _alarm_reading is None
                            else _alarm_reading.standing(_alarm_prev))
            if _alarm_reading is not None and _alarm_prev is None and _alarm_reading.missing:
                _alarm_names = None          # nothing to carry from: say nothing
            # None while the manager is paused or holding on a silent inverter:
            # the last decision's dawn figures are then an old answer.
            dawn_dec = _dawn_decision(dec, store)
            snapshot_age_s = round(max(0.0, time.time() - snap_ts), 1)

            tariff_info = rates.get("tariff_info", {})
            active_today_p, active_tomorrow_p = self._rates_for_tariff(
                tariff_info.get("tariff_key", TARIFF_UNKNOWN), rates)

            # Review 06-12-2026 (finding 84): a reading that is not there is sent
            # as null, never as 0 W, 0% or "On-grid". The snapshot is empty until
            # the first good poll, and with the inverter unreachable at start the
            # pages drew a flat battery on a healthy grid for as long as that
            # lasted. The pages draw null as a dash.
            pv_w   = _whole_or_none(inv.get("pvPowerWatts"))
            bat_w  = _whole_or_none(inv.get("batteryPowerWatts"))
            grid_w = _whole_or_none(inv.get("gridPowerWatts"))
            home_w = _whole_or_none(inv.get("homePowerWatts"))
            soc    = _finite_or_none(inv.get("batterySoc"), 1)

            # For show only: in weak light the plant figure reads low, and the
            # house figure is worked out from it. Everything else keeps both.
            shown_pv_w = shown_solar_w(pv_w, inv.get("pvStrings"))
            from_arrays = shown_pv_w != pv_w
            shown_home_w = home_w
            if from_arrays and grid_w is not None and bat_w is not None:
                shown_home_w = max(0, shown_pv_w + grid_w - bat_w)

            # Hourly forecast: {hour_label: kWh}
            # Scaled by today's band factor so the bars (and their per-hour kWh
            # tooltips) sum to the corrected headline forecast rather than the raw
            # model total — same shape-preserving scaling _write_optimiser_file
            # applies to the optimiser JSON. The cached _hourly_p50_* buckets stay
            # raw: bands are recomputed nightly, so the cache must hold the
            # model's own numbers.
            raw_hourly = fcast.get("_hourly_p50_today", {})
            try:
                hour_factor = float(fcast.get("biasFactorToday", 1.0) or 1.0)
            except (TypeError, ValueError):
                hour_factor = 1.0
            hourly = {}
            for key in sorted(raw_hourly.keys()):
                wh = raw_hourly[key]
                try:
                    hour = int(str(key).split(" ")[1].split(":")[0])
                except (IndexError, ValueError):
                    continue
                hourly[f"{hour:02d}:00"] = round(wh / 1000.0 * hour_factor, 2)

            # Self-sufficiency
            # Batch H, point 9: None for a figure with no reading since midnight.
            # It goes to the page as null ("not known yet"), never as 0.
            def _today(key):
                return self._day_kwh(key, store)

            def _r2(value):
                return None if value is None else round(value, 2)
            home_kwh   = _today("home_daily_kwh")
            import_kwh = _today("grid_import_daily_kwh")
            export_kwh = _today("grid_export_daily_kwh")
            if home_kwh is None or import_kwh is None:
                self_suff = None
            elif home_kwh > 0:
                self_suff = round(max(0.0, (home_kwh - import_kwh) / home_kwh * 100.0), 1)
            else:
                self_suff = 100.0

            # Tomorrow revenue estimate: surplus solar × export rate.
            # Surplus is the optimistic forecast minus expected daily need
            # (auto-calibrated from inverter data, see _build_manager_snapshot).
            # Export rate defaults to 12p (Octopus Outgoing flat) — overridden if
            # the rates_data feed publishes a different export rate.
            tomorrow_solar = float(fcast.get("correctedTomorrowKwh", 0.0))
            profile        = store.get("consumption_profile", []) or []
            tomorrow_need  = sum(profile) if len(profile) == 48 else 22.0
            tomorrow_surplus = max(0.0, tomorrow_solar - tomorrow_need)
            # The price this minute, not the copy the half-hourly refresh left.
            export_rate_p  = self._export_rate_live_p()
            # On a banded export tariff the surplus is midday sun, so it is valued
            # at the band covering noon tomorrow, not whichever band is live now
            # (at 17:00 that was the 27.7p peak, overstating it nearly threefold).
            surplus_rate_p = export_rate_p
            if self._export_tariff_is_banded():
                try:
                    _noon = _london_localise(datetime.combine(
                        _london_today() + timedelta(days=1), datetime.min.time())
                        .replace(hour=12))
                    _band = (self._flux_export_band_p(_noon.astimezone(timezone.utc))
                             if _noon is not None else None)
                    if _band is not None:
                        surplus_rate_p = _band
                except Exception:                       # noqa: BLE001
                    pass
            tomorrow_revenue_gbp = round(tomorrow_surplus * surplus_rate_p / 100.0, 2)

            # ---- Today's economics ----
            # All four numbers — actual import cost, export revenue, what the
            # home would have cost on grid alone, and the net financial benefit
            # of having solar today.  None if no import rate is known yet.
            #
            # Prefer the tariffMonitor device state (always populated from the
            # Octopus refresh cycle) over latest_rates_data which is empty for
            # ~30 minutes after a plugin restart.
            import_rate_p = None
            try:
                r = float(active_today_p or 0.0)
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
                # Final fallback: the elec_unit_rate_p Indigo variable, which
                # is written every 30 minutes by _write_energy_summary_variables
                # and persists across plugin restarts (unlike device states,
                # which deviceStartComm clears to "Initialising").
                try:
                    if "elec_unit_rate_p" in indigo.variables:
                        r = float(indigo.variables["elec_unit_rate_p"].value or 0.0)
                        if r > 0:
                            import_rate_p = r
                except (TypeError, ValueError, KeyError):
                    pass

            # v5.110.0: on a banded tariff TODAY's kWh are valued at the bands
            # they moved in. The rates above are the band live NOW, which is the
            # right thing to display and the wrong thing to multiply a whole
            # day's kWh by.
            import_rate_p, today_export_rate_p = self._live_rates_today_p(
                import_rate_p, export_rate_p)
            # 5.148.0: and the grid-only day at the price of each half hour the
            # house used its energy in, not at the rate the battery bought at.
            grid_only_rate_p, _ = self._grid_only_rate_and_basis(
                _local_today_str(), import_rate_p)
            if None in (home_kwh, import_kwh, export_kwh):
                # No money is worked out from a figure that is not known.
                today_econ = self._compute_daily_economics(0, 0, 0, None, today_export_rate_p)
            else:
                today_econ = self._compute_daily_economics(
                    home_kwh      = home_kwh,
                    import_kwh    = import_kwh,
                    export_kwh    = export_kwh,
                    import_rate_p = import_rate_p,
                    export_rate_p = today_export_rate_p,
                    grid_only_rate_p = grid_only_rate_p,
                )
            # And what the battery holds that it did not at midnight: without it
            # the 2am charge reads as money lost until the day has used it.
            money_card = today_econ
            today_econ = self._shown_or_blank(
                "What the battery has gained or lost today",
                lambda: self._with_today_battery(money_card, inv.get("batterySoc"),
                                                 import_rate_p),
                lambda: Economics.with_battery(money_card, {}))
            yesterday_econ, yesterday_date = self._yesterday_economics(
                export_rate_p          = export_rate_p,
                fallback_import_rate_p = import_rate_p,
                finish                 = lambda card, row: self._shown_or_blank(
                    "What the battery gained or lost yesterday",
                    lambda: self._with_row_battery(card, row),
                    lambda: Economics.with_battery(card, {})),
            )
            periods = self._period_economics_summary(
                export_rate_p          = export_rate_p,
                fallback_import_rate_p = import_rate_p,
            )
            calendar_months = self._calendar_months_summary(
                export_rate_p          = export_rate_p,
                fallback_import_rate_p = import_rate_p,
            )
            # Isolated so a fault in the (newer, network-touching) whole-house
            # block can never blank the rest of /api/status.
            try:
                whole_house = self._whole_house_summary(
                    import_rate_p = import_rate_p,
                    export_rate_p = today_export_rate_p,
                )
            except Exception as exc:
                self.logger.debug(f"[WholeHouse] summary failed: {exc}")
                whole_house = None
            economics = {
                "today":           today_econ,
                "yesterday":       yesterday_econ,
                "yesterday_date":  yesterday_date,
                "periods":         periods,
                "calendar_months": calendar_months,
                "whole_house":     whole_house,
            }

            # Publish the EFFECTIVE storm release point, not the raw pref —
            # _apply_storm_override clamps it to the active reserve target
            # (max(pref, STORM_SOC_*)), so a pref below the reserve would show
            # a release percentage the override never honours during a storm.
            storm_level_now   = store.get("storm_level", "none")
            storm_release_now = self._storm_export_release_pct()
            if storm_level_now in ("amber", "red"):
                storm_release_now = max(storm_release_now, STORM_SOC_AMBER)
            elif storm_level_now == "yellow":
                storm_release_now = max(storm_release_now, STORM_SOC_YELLOW)

            return {
                # When the figures were read, not when this reply was built:
                # the two differ only while a battery command holds the lock.
                "timestamp":  datetime.fromtimestamp(snap_ts).strftime("%H:%M:%S"),
                "snapshot_age_s": snapshot_age_s,
                "battery": {
                    "soc_pct":  soc,
                    "power_w":  bat_w,
                    # Published so dashboards can turn SOC into kWh without
                    # hardcoding this system's pack size — energy.html carried
                    # its own 35.04 literal, which is wrong for anyone else
                    # running the plugin.
                    # v5.70.0: read the PREF, not the module constant. Every
                    # control path (_calculate_24h_balance, the dawn reserve,
                    # flood prevention) uses the pref with the constant only
                    # as a fallback, so publishing the constant here meant the
                    # dashboards would have silently disagreed with the battery
                    # logic the moment the pref was changed — and it is about
                    # to be, since the rated capacity is 36.16 kWh and the
                    # measured SOC-to-kWh relationship is ~35.6, not 35.04.
                    "capacity_kwh": _as_float(
                        self.pluginPrefs.get("batteryCapacityKwh"), BATTERY_CAPACITY_KWH),
                    # The inverter's own nameplate (register 30548 / plant
                    # 30083), for comparison against the configured figure.
                    "rated_capacity_kwh": inv.get("ratedCapacityKwh"),
                    # v5.68.0 — what CAN be said about the individual packs.
                    # The inverter publishes no per-pack registers, but the
                    # three aggregates below bound the distribution, and
                    # analyse_pack_balance turns them into a verdict. None
                    # when the figures cannot support one.
                    "temp_c":       inv.get("batteryTempC"),
                    "temp_max_c":   inv.get("batteryMaxTempC"),
                    "temp_min_c":   inv.get("batteryMinTempC"),
                    "cell_v":       inv.get("batteryCellVoltage"),
                    "soh_pct":      inv.get("batterySoh"),
                    "pack_count":   self._pack_count(),
                    "pack_balance": analyse_pack_balance(
                        inv.get("batteryTempC"), inv.get("batteryMaxTempC"),
                        inv.get("batteryMinTempC"), self._pack_count()),
                },
                "grid_quality": {
                    # A grid event is ultimately a frequency problem, so this
                    # is the quantity the whole VPP scheme exists to defend.
                    "frequency_hz": inv.get("gridFrequencyHz"),
                    # v5.71.0 — the REAL measured voltage (register 31011), not
                    # the 230 V nameplate. UK statutory ceiling is 253.0 V and
                    # an inverter must curtail above it, so a high reading here
                    # costs export revenue and the cause is the DNO's network.
                    "voltage_v":     inv.get("gridVoltageV"),
                    "current_a":     inv.get("gridCurrentA"),
                    "statutory_max_v": 253.0,
                    "statutory_min_v": 216.2,
                },
                "inverter_health": {
                    # v5.69.0 — the inverter's own diagnostics, named from the
                    # official V2.7 protocol.
                    "pcs_temp_c":     inv.get("pcsInternalTempC"),
                    "insulation_mohm": inv.get("insulationResistanceMohm"),
                    # 5.151.0: from the alarm words, named, the same set the
                    # inverter device shows. An alarm only an unread word could
                    # carry stays standing (carried from the alarm record), and
                    # with no record to carry from, a reading with unread words
                    # is None: an alarm not read is not one cleared.
                    "alarm": (None if _alarm_names is None
                              else ("raised" if _alarm_names else "clear")),
                    "alarm_names": (None if _alarm_names is None
                                    else sorted(_alarm_names)),
                },
                "solar": {
                    "power_w":        shown_pv_w,
                    "from_arrays":    from_arrays,
                    "today_kwh":      round(fcast.get("correctedTodayKwh",     0.0), 1),
                    "tomorrow_kwh":   round(fcast.get("correctedTomorrowKwh",  0.0), 1),
                    "bias_factor":    round(fcast.get("biasFactor",            1.0), 3),
                    "remaining_kwh":  round(fcast.get("remainingTodayKwh",     0.0), 1),
                    "tomorrow_surplus_kwh":  round(tomorrow_surplus, 1),
                    "tomorrow_revenue_gbp":  tomorrow_revenue_gbp,
                    "export_rate_p":         round(export_rate_p, 2),
                    "actual_today_kwh":      _r2(_today("pv_daily_kwh")),
                    "peak_w":                store.get("peak_pv_w", 0),
                    "peak_time":             store.get("peak_pv_time", ""),
                    "lifetime_kwh":          inv.get("pvLifetimeKwh"),
                    "total_kwp":             self._total_kwp(),
                    # v5.67.0: live per-PV-string readings. [] when the
                    # inverter doesn't report them — the dashboards hide the
                    # strip rather than drawing invented zeros.
                    "strings":               self._pv_strings_status(inv),
                },
                "grid": {
                    "power_w": grid_w,
                    "status":  inv.get("gridStatus"),
                },
                "home": {
                    "load_w": shown_home_w,
                },
                "decision": self._with_dawn_outlook(store, fcast, dawn_dec, {
                    "action":        dec.action         if dec else "unknown",
                    "reason":        dec.reason         if dec else "",
                    # None (JSON null) when there is no forecast; the page shows a dash.
                    "soc_at_dawn_kwh": (_finite_or_none(dawn_dec.soc_at_dawn_kwh, 1)
                                        if dawn_dec else None),
                }),
                # 5.148.0: the Flux controller's own account of itself, so a
                # page does not have to read the manager's decision for it.
                "flux": self._flux_status_payload(),
                "tariff": {
                    "name":         tariff_info.get("display_name", "Unknown"),
                    "product_code": tariff_info.get("product_code", ""),
                    "today_p":      active_today_p,
                    "tomorrow_p":   active_tomorrow_p,
                    # v5.110.0: every band on each side with the local times it
                    # runs, so a page can show the whole tariff rather than one
                    # number. Empty tiers mean a flat side: use today_p /
                    # export_rate_p as before.
                    **self._tariff_sides_payload(export_rate_p),
                },
                "today_summary": {
                    "pv_kwh":     _r2(_today("pv_daily_kwh")),
                    "import_kwh": _r2(import_kwh),
                    "export_kwh": _r2(export_kwh),
                    "home_kwh":   _r2(home_kwh),
                    "peak_soc":   round(store.get("peak_soc",            0.0), 1),
                    "min_soc":    round(store.get("min_soc",           100.0), 1),
                    "self_suff":  self_suff,
                    # v5.89.0
                    "battery_charge_kwh":    _r2(_today("battery_charge_daily_kwh")),
                    "battery_discharge_kwh": _r2(_today("battery_discharge_daily_kwh")),
                    "balance_kwh":           round(store.get("energy_balance_kwh", 0.0), 2),
                    "partial":               bool(store.get("energy_day_partial", False)),
                },
                "vpp": {
                    "state":     store.get("vpp_state",  "idle"),
                    "active":    store.get("vpp_active", False),
                    # Was hardcoded "" from the day this block was written, so
                    # every consumer that appends it produced a dangling
                    # "VPP event announced:" with the one useful fact — WHEN —
                    # missing. Live-spotted 30-07-2026 on the phone.
                    "event_str": self._vpp_event_str(),
                    # The same window in parts, so a page can count down to it
                    # without parsing that sentence. None = nothing announced.
                    "next_event": self._vpp_next_event_info(),
                    # Feed health travels WITH the answer. "No event announced"
                    # and "the feed has been dead for six weeks" look identical
                    # otherwise, and that is exactly how a revoked token hid
                    # from 15-Jun to 30-Jul-2026.
                    "api_status": store.get("vpp_api_error") or "OK",
                    "earnings":   self._vpp_earnings_brief(),
                },
                "storm": {
                    "level": storm_level_now,
                    "export_suppressed": store.get("storm_export_suppressed", False),
                    "export_release_pct": storm_release_now,
                },
                "power_cut": {
                    "events":  (store.get("power_cut_events", []) or [])[-10:],
                    "ongoing": store.get("power_cut_started_at") is not None,
                    "lockout_active": store.get("power_cut_lockout_active", False),
                    "export_suppressed": store.get("power_cut_export_suppressed", False),
                    "lockout_soc_floor": self._power_cut_lockout_soc_floor(),
                    "lockout_min_soc": self._power_cut_lockout_min_soc(),
                    # True when export is running mid-lockout because today's solar
                    # refills the reserve on its own — lets the Lockout chip explain
                    # itself rather than looking like a bug.
                    "solar_release_active": store.get("power_cut_solar_release", False),
                },
                "forecast_accuracy": (
                    self.forecast.get_accuracy_summary(window_days=7)
                    if self.forecast else
                    {"days": 0, "mape_pct": 0.0, "mean_factor": 1.0,
                     "over_count": 0, "under_count": 0}
                ),
                "economics": economics,
                "flags": {
                    "export_active":         store.get("export_active",         False),
                    "solar_overflow_active": store.get("solar_overflow_active", False),
                    "import_active":         store.get("import_active",         False),
                    # Octopus session state. Added 03-Sep-2026 because it was
                    # NOT observable from anywhere: the window cache lives only
                    # in memory, so half an hour before a live session there was
                    # no way to answer "is this armed?" without waiting to see
                    # whether it fired. A feature you cannot check before it runs
                    # can only be verified after it has already failed.
                    "saving_session_export_active":
                        store.get("saving_session_export_active", False),
                    "happy_hour_import_active":
                        store.get("happy_hour_import_active", False),
                    # Live connection state — latest_inverter_data is kept at
                    # last-known-good on failure, so bool(inv) could never go
                    # false again after the first successful poll.
                    "modbus_connected":      bool(self.modbus and self.modbus.connected),
                },
                "octopus_sessions": {
                    # The cached windows, so an armed session is visible BEFORE
                    # its start rather than inferred afterwards from whether the
                    # battery moved. Direction is included because it decides
                    # which way the window drives: TURN_DOWN exports,
                    # WEEKEND_HAPPY_HOUR imports, and anything else drives
                    # nothing at all.
                    "windows":    store.get("saving_sessions_windows") or [],
                    "next_start": store.get("saving_sessions_next_start"),
                    # Everything announced, joined or not, for display. A reader
                    # that shows only `windows` cannot say "there is a session
                    # tonight and you are NOT in it", because an un-joined
                    # session is absent from that list entirely — the absent-state
                    # trap, where silence reads as all-clear.
                    "upcoming":   store.get("saving_sessions_upcoming") or [],
                    # v5.116.0, display only: every joined event with Octopus's
                    # own result, the balances, and what is owed for free hours.
                    "history":        store.get("saving_sessions_history") or [],
                    "token_balance":  store.get("happy_hour_tokens"),
                    "points_balance": store.get("octopoints_balance"),
                    "free_hour_credits": store.get("free_hour_credits") or [],
                },
                "hourly_forecast": hourly,
            }
        finally:
            _octopus_memory_only(_was)

    @staticmethod
    def _compute_daily_economics(home_kwh, import_kwh, export_kwh,
                                 import_rate_p, export_rate_p,
                                 grid_only_rate_p=None):
        """Delegates to economics.Economics — see that module."""
        return Economics._compute_daily_economics(
            home_kwh, import_kwh, export_kwh, import_rate_p, export_rate_p,
            grid_only_rate_p=grid_only_rate_p)

    def _total_kwp(self):
        """Sum of configured PV array peak power (kWp) — for the solar yield figure."""
        try:
            if self.forecast and getattr(self.forecast, "arrays", None):
                return round(sum(float(a.get("kwp", 0)) for a in self.forecast.arrays), 2)
        except Exception:
            pass
        return 0.0

    def _calendar_months_summary(self, export_rate_p, fallback_import_rate_p,
                                 year=None):
        """Delegates to economics.Economics — see that module."""
        return self._econ._calendar_months_summary(
            export_rate_p, fallback_import_rate_p, year)

    def _yesterday_economics(self, export_rate_p, fallback_import_rate_p, finish=None):
        """Delegates to economics.Economics — see that module."""
        return self._econ._yesterday_economics(export_rate_p, fallback_import_rate_p, finish)

    def get_dashboard_calendar(self, year):
        """Return calendar_months summary for a specific year.

        Backs the /api/calendar?year=YYYY endpoint so the dashboard's year
        selector can fetch historical years on demand instead of dumping
        every year into every /api/status response.
        """
        try:
            yi = int(year)
        except (TypeError, ValueError):
            yi = _london_wall_clock().year
        # Resolve export rate same as in get_dashboard_data
        export_rate_p = self._export_rate_live_p()
        # Best-effort current import rate for fallback
        fallback_rate = None
        try:
            t = (self.latest_rates_data or {}).get("tracker", {}) or {}
            r = float(t.get("today_p") or 0.0)
            if r > 0:
                fallback_rate = r
        except (TypeError, ValueError):
            pass
        if fallback_rate is None:
            try:
                if "elec_unit_rate_p" in indigo.variables:
                    r = float(indigo.variables["elec_unit_rate_p"].value or 0.0)
                    if r > 0:
                        fallback_rate = r
            except (TypeError, ValueError, KeyError):
                pass
        _was = _octopus_memory_only(True)      # a web request: never wait on Octopus
        try:
            return self._calendar_months_summary(
                export_rate_p          = export_rate_p,
                fallback_import_rate_p = fallback_rate,
                year                   = yi,
            )
        finally:
            _octopus_memory_only(_was)

    def get_dashboard_years(self):
        """Return the sorted list of years that have at least one daily record."""
        path = os.path.join(self.data_dir, "daily_history.json")
        if not os.path.exists(path):
            return {"years": []}
        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except (OSError, ValueError):
            return {"years": []}
        years = sorted({(r.get("date") or "")[:4] for r in records
                        if (r.get("date") or "")[:4].isdigit()})
        return {"years": years}

    def _with_today_battery(self, card, soc_now_pct, day_rate_p):
        """Today's card with the battery's change since midnight counted in."""
        today  = _local_today_str()
        change = self._day_battery_change(today, soc_now_pct, day_rate_p, is_today=True)
        de     = getattr(self, "daily_energy", None)
        anchor = (de.anchors.get(today) if de is not None else None) or {}
        return Economics.with_battery(card, change,
                                      self._money_is_partial(anchor.get("sources")))

    def _shown_or_blank(self, what, work, blank):
        """`work()`, or `blank()` when it fails: one figure must not take the page down.

        Said in the log once, and again only if it has worked in between.
        """
        said = self.__dict__.setdefault("_page_faults_said", set())
        try:
            shown = work()
        except Exception as exc:                            # noqa: BLE001
            if what not in said:
                said.add(what)
                self.logger.warning(
                    f"[Web page] {what} could not be worked out ({exc!r}), so it is left "
                    f"blank. Nothing the battery does depends on it.")
            return blank()
        said.discard(what)
        return shown

    def _with_row_battery(self, card, row):
        """Yesterday's card, from the figures saved with its row where there are any.

        A row without them (written before they were saved, or a midnight that
        could not read the battery) is worked out from the two midnights.
        """
        change = {key: row.get(key) for key in Economics.BATTERY_CHANGE_KEYS}
        if change["battery_change_gbp"] is None:
            date_str = str(row.get("date") or "")
            change = self._day_battery_change(
                date_str, self._midnight_soc_pct(self._day_after(date_str)),
                card.get("import_rate_p"), is_today=False)
        return Economics.with_battery(card, change,
                                      self._money_is_partial(row.get("energy_sources")))

    def _with_dawn_outlook(self, store, fcast, dawn_dec, decision):
        """The decision block with its dawn figures, read from the plan ahead.

        The manager's own projection leaves out tonight's planned charge, so it
        said the battery would be all but empty at dawn on every winter evening.
        The plan counts the charge. Where the plan cannot answer (none, held,
        old, or not reaching the next sunrise) the manager's figure is given and
        soc_at_dawn_basis says "no-charge". Its verdict is then True when the
        battery stays above its reserve even so, and otherwise None, never
        False: tonight's charge is not in it. While that sum cannot be right (an
        evening sale it leaves out is still to come, or it is about this
        morning) the basis is "no-charge" with no figure: not known yet. No
        basis at all means there is nothing to go on. Nothing here is read by a
        decision.
        """
        return self._shown_or_blank(
            "The battery at sunrise",
            lambda: self._dawn_outlook(store, fcast, dawn_dec, decision),
            lambda: {**decision, "dawn_at": None, "soc_at_dawn_kwh": None,
                     "soc_at_dawn_pct": None, "soc_at_dawn_basis": None,
                     "soc_at_dawn_after_charge": None, "dawn_viable": None})

    def _dawn_outlook(self, store, fcast, dawn_dec, decision):
        """The work of _with_dawn_outlook, which says what the fields mean."""
        now       = datetime.now(timezone.utc)
        capacity  = _as_float(self.pluginPrefs.get("batteryCapacityKwh"), BATTERY_CAPACITY_KWH)
        forecaster = getattr(self, "forecast", None)
        lat = getattr(forecaster, "latitude", None)
        lon = getattr(forecaster, "longitude", None)
        sunrise = None
        if _forward_plan is not None and isinstance(lat, (int, float)) \
                and isinstance(lon, (int, float)):
            sunrise = _forward_plan.next_sunrise(now, lat, lon)
        found = None
        if sunrise is not None and not store.get("dawn_forecast_held"):
            found = _forward_plan.at_sunrise(
                getattr(self, "_forward_plan_payload", None), now, sunrise)
        out = dict(decision)
        out["dawn_at"] = None if sunrise is None else sunrise.strftime("%Y-%m-%dT%H:%M:%SZ")
        if found is not None:
            out["soc_at_dawn_kwh"]          = round(found["soc_pct"] / 100.0 * capacity, 1)
            out["soc_at_dawn_pct"]          = round(found["soc_pct"], 1)
            out["soc_at_dawn_basis"]        = "plan"
            out["soc_at_dawn_after_charge"] = found["after_charge"]
            out["dawn_viable"]              = found["viable"]
            return out
        kwh = decision.get("soc_at_dawn_kwh") if sunrise is not None else None
        not_yet = kwh is not None and (self._sale_before(sunrise, now)
                                       or not self._manager_dawn_follows(sunrise, now, fcast))
        if not_yet:
            kwh = None
        known = kwh is not None
        lasts = known and dawn_dec.soc_at_dawn_kwh > (
            self._policy_discharge_floor_pct() / 100.0 * capacity)
        out["soc_at_dawn_kwh"]          = kwh
        out["soc_at_dawn_pct"]          = (round(kwh / capacity * 100.0, 1)
                                           if known and capacity > 0 else None)
        out["soc_at_dawn_basis"]        = "no-charge" if known or not_yet else None
        out["soc_at_dawn_after_charge"] = False if known else None
        out["dawn_viable"]              = True if lasts else None
        return out

    def _dawn_states(self, decision):
        """(socAtDawn, dawnViable) as the Battery Manager device shows them.

        5.155.1: the plan ahead's figure for the next sunrise, the one the
        dashboards give, and blank when no fresh plan reaches it. Until then the
        device had the manager's own sum. That leaves out the 4pm sale and
        tonight's charge, so it stood at the 1% floor from the evening until the
        2am charge, and a device has no room to say so beside it.

        With the Flux strategy off there is no plan and no planned sale or
        charge: the manager does the night itself, and its own sum stands.
        """
        if not self._flux_armed():
            return _dawn_state_value(decision.soc_at_dawn_kwh), _dawn_viable_state_value(decision)
        # given no figure of the manager's to fall back on, so with no plan both are None
        # (a name of its own, or a pass here would clear the page's "already said")
        shown  = self._shown_or_blank(
            "The device's battery at sunrise",
            lambda: self._dawn_outlook(self.store, self.latest_forecast_data, None, {}),
            lambda: {"soc_at_dawn_kwh": None, "dawn_viable": None})
        viable = shown["dawn_viable"]
        return _dawn_state_value(shown["soc_at_dawn_kwh"]), "" if viable is None else str(viable)

    def _sale_before(self, sunrise, now):
        """Whether the 4pm to 7pm sale could still take from the battery before `sunrise`.

        The manager's projection knows nothing of that sale. On 9 December 2026
        it read 13.6 kWh at 10:05am and 0.4 kWh at 7:05pm, for the same sunrise.
        """
        if not self._flux_armed():
            return False
        end  = _flux_strategy.FLUX_PEAK_END
        over = now.astimezone(_london_tz()).replace(hour=end.hour, minute=end.minute,
                                                    second=0, microsecond=0)
        return now < over < sunrise

    def _manager_dawn_follows(self, sunrise, now, fcast):
        """Whether the manager's projection runs to the dawn after `sunrise`.

        The manager's dawn is the first forecast hour with real sun in it, often
        10am or 11am in winter and never after noon (BatteryManager.next_dawn).
        Between sunrise and that hour it is still projecting to this morning, so
        its figure is not about the next sunrise: it read 30 kWh there and then
        fell to 10 as that hour passed.
        """
        # A decision can be a minute or two old, so allow for its age.
        as_at = now - timedelta(seconds=2 * MANAGER_EVAL_INTERVAL)
        fcast = fcast or {}
        dawn = BatteryManager.next_dawn(
            as_at, as_at.astimezone(_london_tz()), fcast.get("_dawn_times") or {},
            fcast.get("_hourly_p50_today") or {})
        return abs((dawn - sunrise).total_seconds()) < 12 * 3600

    def get_dashboard_history(self, hours=24):
        """Return half-hourly slots for the last N hours from the SQLite store.

        Used by the dashboard's /api/history endpoint to plot SOC and energy
        flows over time.  Returns a JSON-serialisable dict:
            {"hours": N, "slots": [{"start","t","soc_start","soc_end","pv_kwh",
                                    "import_kwh","export_kwh","home_kwh",
                                    "charge_kwh","discharge_kwh","action"}, ...]}
        charge_kwh and discharge_kwh are the battery's own figures, None for a
        half hour that did not record them. "t" is when a record ended and "start"
        when it began: a record around a restart or midnight is not 30 minutes.
        """
        db_path = os.path.join(self.data_dir, "energy_timeseries.db")
        if not os.path.exists(db_path):
            return {"hours": hours, "slots": []}
        # The half-hourly rows are labelled by the London clock, so the cut-off
        # is taken from it too (06-12-2026).
        cutoff = (_london_wall_clock()
                  - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")
        con = None
        slots = []
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            cur = con.execute(
                """SELECT slot_start, slot_end,
                          battery_soc_start_pct, battery_soc_end_pct,
                          pv_kwh, grid_import_kwh, grid_export_kwh, home_kwh,
                          manager_action, battery_charge_kwh, battery_discharge_kwh
                     FROM halfhourly
                    WHERE slot_end >= ?
                 ORDER BY slot_end ASC""",
                (cutoff,),
            )
            for row in cur.fetchall():
                slots.append({
                    "start":      row[0],
                    "t":          row[1],
                    "soc_start":  row[2],
                    "soc_end":    row[3],
                    "pv_kwh":     row[4],
                    "import_kwh": row[5],
                    "export_kwh": row[6],
                    "home_kwh":   row[7],
                    "action":     row[8] or "",
                    "charge_kwh":    row[9],
                    "discharge_kwh": row[10],
                })
        except sqlite3.Error as exc:
            self.logger.debug(f"[Dashboard] history query failed: {exc}")
        finally:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
        return {"hours": hours, "slots": slots}

    def get_dashboard_daily(self, days=30):
        """Return per-day totals for the last N days from daily_history.json.

        Used by /api/daily for the longer-range bar charts.
        """
        path = os.path.join(self.data_dir, "daily_history.json")
        if not os.path.exists(path):
            return {"days": days, "records": []}
        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except (OSError, ValueError):
            return {"days": days, "records": []}
        return {"days": days, "records": records[-days:]}

    def get_dashboard_halfhourly(self, days=30):
        """Every half-hourly slot from the last N days, plus the free-hour credits.

        5.146.0, for the Dashboards Savings page, which needs months of slots where
        /api/history stops at a week. Rows are lists in HALFHOURLY_FIELDS order to
        keep a year of them under a megabyte. `import_rate_p` is the unit price the
        slot was recorded at (the column is still called tracker_price_p from the
        Tracker days; on Flux it holds the band). Battery charge and discharge are
        null before 13-09-2026, when they started being recorded.

        free_hour_credits: [{"date", "pence", "reason", "for"}] from the credit keys
        the free-hour ledger has matched to an hour, so a credit counts once.
        "date" is the day it was paid, "for" the day of the free hour it paid for
        (null where that is not known). free_hour_waiting: the days of free hours
        whose credit has not all arrived."""
        db_path = os.path.join(self.data_dir, "energy_timeseries.db")
        cutoff = (_london_wall_clock()
                  - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
        rows = []
        if os.path.exists(db_path):
            con = None
            try:
                con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
                cur = con.execute(
                    """SELECT slot_start, slot_end, pv_kwh, home_kwh,
                              grid_import_kwh, grid_export_kwh,
                              battery_soc_start_pct, battery_soc_end_pct,
                              tracker_price_p, battery_charge_kwh,
                              battery_discharge_kwh
                         FROM halfhourly
                        WHERE slot_start >= ?
                     ORDER BY slot_start ASC""",
                    (cutoff,),
                )
                rows = [list(r) for r in cur.fetchall()]
            except sqlite3.Error as exc:
                self.logger.debug(f"[Dashboard] half-hourly query failed: {exc}")
            finally:
                if con is not None:
                    try:
                        con.close()
                    except sqlite3.Error:
                        pass
        credits, waiting = [], []
        try:
            ledger = self._load_free_hour_ledger()
            days_for = _fh_credits.credit_days(ledger)
            now = datetime.now(timezone.utc)
            waiting = sorted(
                day for day, claim in (ledger.get("claims") or {}).items()
                if not claim.get("closed_at")
                and _fh_credits.status(claim, now)["state"] in (
                    _fh_credits.STATE_MEASURING, _fh_credits.STATE_AWAITING,
                    _fh_credits.STATE_LATE, _fh_credits.STATE_SHORT))
            for key in ledger.get("assigned_credit_keys") or []:
                parts = str(key).split("|")
                if len(parts) == 3:
                    try:
                        credits.append({"date": parts[0], "pence": int(parts[1]),
                                        "reason": parts[2], "for": days_for.get(key)})
                    except ValueError:
                        continue
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Dashboard] free-hour credits unreadable: {exc!r}")
        # Every Axle payment on the ledger, not the recent dozen /api/vpp lists:
        # [{"type", "start", "end", "pence", "kwh"}] as Axle reported them.
        axle = []
        try:
            led = _vpp_ledger.load_ledger(_vpp_ledger.ledger_path(self.data_dir))
            for t in ((led.get("axle") or {}).get("transactions") or []):
                try:
                    pence = int(t.get("credit_pence"))
                except (TypeError, ValueError):
                    continue
                axle.append({"type": str(t.get("transaction_type") or ""),
                             "start": t.get("start_time"), "end": t.get("end_time"),
                             "pence": pence, "kwh": t.get("flex_kwh")})
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Dashboard] VPP ledger unreadable: {exc!r}")
        return {"days": days, "fields": list(self.HALFHOURLY_FIELDS),
                "rows": rows, "free_hour_credits": credits,
                "free_hour_waiting": waiting, "axle_payments": axle}

    def get_dashboard_bills(self):
        """What Octopus really billed, with this plugin's own sums for the same days.

        For /api/bills; bills.py describes the reply. The bills come from memory: no
        request makes a call to Octopus. The daily rows are read at the moment of
        asking, so a day that has been repaired shows at once. {"bills": []} with no
        `read_at` is a plugin that has never read any, or cannot open its record now.
        """
        book = self._bills_book() if _bills is not None else None
        if book is None:
            return {"read_at": None, "failing_since": None, "bills": []}
        records, keys = [], None
        if book["statements"]:
            records = self.get_dashboard_daily(days=36600)["records"]
            try:
                keys = self._load_free_hour_ledger().get("assigned_credit_keys") or []
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[Bills] free-hour credits unreadable: {type(exc).__name__}")
        return _bills.reply(book, records, keys)

    def get_dashboard_export_sync(self):
        """Public accessor used by the /api/export-sync dashboard endpoint.

        Answered from memory (audit of batch E): this runs on the web server's
        own thread, and the comparison asks Octopus for a week of days one at a
        time. See _compute_export_sync and _export_sync_from_memory.
        """
        _was = _octopus_memory_only(True)
        try:
            return self._compute_export_sync(force=False)
        except Exception as exc:
            return {"available": False, "reason": f"compute failed: {exc}"}
        finally:
            _octopus_memory_only(_was)

    def _resolve_dashboard_host(self):
        """Resolve the host shown in the dashboard URL log line.

        Order of precedence: DASHBOARD_HOST in IndigoSecrets.py, then dashboardHost
        in PluginConfig, then auto-detect via socket.  Auto-detect is the silent
        default and needs no warning: the host is only used to write the address
        shown for a dashboard set to "Whole network". It has no say in where the
        server listens; that is _resolve_dashboard_bind, loopback unless widened.
        """
        host = DASHBOARD_HOST or self.pluginPrefs.get("dashboardHost", "")
        if host:
            return host
        try:
            import socket
            # UDP connect to a public address (no packets sent) — tells the OS
            # which local interface IP would route outbound traffic.
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("8.8.8.8", 80))
                host = s.getsockname()[0]
            finally:
                s.close()
        except Exception as exc:
            log(f"[Web] Could not auto-detect LAN IP ({exc}); falling back to localhost", level="WARNING")
            host = "localhost"
        return host

    def _resolve_dashboard_bind(self):
        """Return the address the dashboard should bind to.

        Loopback is the default and the right answer for almost everyone: the
        Dashboards plugin proxies to 127.0.0.1 server-side, so the energy and
        cost pages keep working, and nothing is exposed to the LAN. Widening it
        is deliberate, and requires a token.
        """
        if self.pluginPrefs.get("dashboardBind", "loopback") == "all":
            return DASHBOARD_BIND_ALL
        return DASHBOARD_BIND_LOOPBACK

    def _resolve_dashboard_token(self):
        """Return the dashboard access token, generating and storing one if needed.

        IndigoSecrets first, then PluginConfig, then a generated token kept in a
        0600 file beside the plugin's other data. The file rather than the prefs
        because pluginPrefs are only flushed on a graceful shutdown, and a token
        that vanishes after a crash locks the user out of their own dashboard.
        """
        token = (SIGEN_DASHBOARD_TOKEN
                 or self.pluginPrefs.get("dashboardToken", "")).strip()
        if token:
            return token

        path = os.path.join(self.data_dir, "dashboard_token.txt")
        try:
            with open(path, encoding="utf-8") as handle:
                token = handle.read().strip()
            if token:
                return token
        except OSError:
            pass

        # One already minted in this run that could not be saved: the same one
        # again. A fresh token at every call gave the menu a link the running
        # server refused, and restarted the server at every settings save.
        token = getattr(self, "_minted_dashboard_token", "")
        if token:
            return token

        # No token anywhere — mint one. Done even for a loopback bind so that
        # widening the bind later is a one-field change rather than a puzzle.
        import secrets
        token = secrets.token_urlsafe(24)
        self._minted_dashboard_token = token
        try:
            _write_private_text(path, token)
        except OSError as exc:
            log(f"[Web] Could not save the dashboard token in {self.data_dir}, so "
                f"it lasts only until the plugin next restarts and a new one is "
                f"made then. The fault was {exc!r}.", level="WARNING")
        return token

    def _dashboard_url(self, with_token=True):
        """The URL that actually works right now, token included where needed.

        with_token=False (5.142.0) for the automatic start-up and wake lines: they
        put the token in the event log and the daily log files every time. The
        Plugins menu item still shows the full link when it is asked for.
        """
        if self._resolve_dashboard_bind() == DASHBOARD_BIND_LOOPBACK:
            return f"http://127.0.0.1:{WEB_DASHBOARD_PORT}/"
        host = self._resolve_dashboard_host()
        if not with_token:
            return (f"http://{host}:{WEB_DASHBOARD_PORT}/ (token needed: Plugins > "
                    f"Sigenergy Manager > Show Web Dashboard Access)")
        return (f"http://{host}:{WEB_DASHBOARD_PORT}/"
                f"?token={self._resolve_dashboard_token()}")

    def _restart_dashboard_if_changed(self):
        """Apply a changed dashboard bind or token now, not at the next restart
        (5.142.0). Switching back to "This machine only" used to leave the server
        listening on every interface, with the old token, until the plugin
        restarted, while the menu already said "this machine only"."""
        bind  = self._resolve_dashboard_bind()
        token = self._resolve_dashboard_token()
        dash  = getattr(self, "web_dashboard", None)
        if dash is not None and getattr(dash, "_bind_host", None) == bind \
                and getattr(dash, "_token", None) == token:
            return
        try:
            if dash is not None:
                dash.stop()
            self.web_dashboard = WebDashboard(self, port=WEB_DASHBOARD_PORT,
                                              bind_host=bind, auth_token=token)
            self.web_dashboard.start()
            log(f"[Web] Dashboard settings changed - restarted at "
                f"{self._dashboard_url(with_token=False)}")
        except Exception as exc:
            log(f"[Web] Dashboard restart after a settings change failed: {exc}",
                level="ERROR")

    def _pv_strings_status(self, inv):
        """Per-string list for /api/status: [{n, label, v, a, w, kwp?}, ...].

        [] when the inverter reports none — consumers hide rather than invent.
        kwp rides along only when the pvStringLabels pref supplies it, so the
        dashboards can scale each string's bar to its own capacity once the
        string→roof mapping is named."""
        strings = (inv or {}).get("pvStrings") or []
        labels = _parse_pv_string_labels(
            self.pluginPrefs.get("pvStringLabels", ""), len(strings))
        out = []
        for i, s in enumerate(strings):
            entry = {"n": i + 1, "label": labels[i]["label"],
                     "v": s.get("v"), "a": s.get("a"), "w": s.get("w")}
            if labels[i]["kwp"]:
                entry["kwp"] = labels[i]["kwp"]
            out.append(entry)
        return out

    def get_dashboard_day_patterns(self):
        """The /api/day-patterns payload (5.122.0): how the house uses electricity
        through each kind of day, for the Dashboards Energy page.

        One entry per DAY_SHAPE_GROUPS group, each with 48 half-hourly kWh:
          kwh           what the plugin plans that day with — its own measured
                        pattern when it has one, else the everyday one;
          everyday_kwh  the everyday (all-days) pattern scaled to the same total,
                        so the page can show what the day's own pattern changed.
        The totals are the automatic day figures, the same ones
        sigen_site_config.json publishes. `today_weekday` lets the page open on
        today's group. While the house is marked empty the plugin plans from the
        empty-house pattern and no day has its own, which `away` says.
        """
        profile = [float(v) for v in (self.store.get("consumption_profile") or [])]
        if len(profile) != 48 or sum(profile) <= 0.0:
            return {"available": False, "groups": [],
                    "reason": "the plugin has not built a consumption pattern yet"}
        live_daily = sum(profile)
        away = bool(self.store.get("away_active"))
        scales = (1.0, 1.0, 1.0, 1.0) if away else _need_scales(*self._measured_day_uplifts())
        shaped = self._day_profiles()
        used   = self.store.get("day_shape_days") or {}
        groups = []
        for group in DAY_SHAPE_GROUPS:
            wd    = group[0]
            level = live_daily * scales[_NEED_SCALE_INDEX.get(wd, 0)]
            everyday = [round(v * level / live_daily, 4) for v in profile]
            own   = shaped.get(wd)
            label, _noun = _day_group_words(group)
            groups.append({
                "key":          "-".join(dict.fromkeys(
                                    (_WEEKDAY_NAMES[group[0]][:3], _WEEKDAY_NAMES[group[-1]][:3]))).lower(),
                "label":        label,
                "weekdays":     list(group),
                "own_pattern":  own is not None,
                "days_used":    int(used.get(wd, 0) or 0),
                "min_days":     DAY_SHAPE_MIN_DAYS,
                "total_kwh":    round(level, 2),
                "kwh":          list(own) if own is not None else everyday,
                "everyday_kwh": everyday,
            })
        return {
            "available":     True,
            "away":          away,
            "window_days":   DAY_UPLIFT_WINDOW_DAYS,
            "today_weekday": _to_london(datetime.now(timezone.utc)).weekday(),
            "groups":        groups,
        }

    def _band_tiers(self, side, date_str=None, now_utc=None):
        """One side's distinct prices for a local day, cheapest first, with the
        local windows each runs in. [] unless the whole day is published.

        [{"label": "Peak", "p": 34.0999, "windows": [{"start": "16:00",
          "end": "19:00", "current": False}], "current": False}, ...]

        A band running over midnight is shown as one window ("19:00" to "02:00")
        rather than two halves of the same band at either end of the page.
        """
        if not self._tariff_is_banded(side):
            return []
        date_str = date_str or _local_today_str()
        bounds = self._day_bounds_utc(date_str)
        spans  = self._flux_rate_spans(self._BAND_SIDES[side][0])
        if bounds is None or not spans:
            return []
        a, b = bounds
        pieces = sorted((max(s.start, a), min(s.end, b), round(float(s.p), 4))
                        for s in spans if s.end > a and s.start < b)
        # Must tile the day exactly: a gap would show an invented window.
        cursor = a
        for start, end, _ in pieces:
            if start > cursor:
                return []
            cursor = max(cursor, end)
        if cursor < b:
            return []
        merged = []
        for start, end, p in pieces:
            if merged and merged[-1][2] == p and merged[-1][1] >= start:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end), p)
            else:
                merged.append((start, end, p))
        now = now_utc or datetime.now(timezone.utc)
        windows = [{"start": s, "end": e, "p": p, "current": s <= now < e}
                   for s, e, p in merged]
        if len(windows) > 1 and windows[0]["p"] == windows[-1]["p"]:
            first = windows.pop(0)
            windows[-1] = {"start": windows[-1]["start"], "end": first["end"],
                           "p": first["p"],
                           "current": windows[-1]["current"] or first["current"]}
        prices = sorted({w["p"] for w in windows})
        labels = self._TIER_LABELS.get(len(prices)) or tuple(
            f"Band {i + 1}" for i in range(len(prices)))
        tiers = []
        for price, label in zip(prices, labels):
            own = [w for w in windows if w["p"] == price]
            own.sort(key=lambda w: _to_london(w["start"]).strftime("%H:%M"))
            tiers.append({
                "label":   label,
                "p":       price,
                "current": any(w["current"] for w in own),
                "windows": [{"start":   _to_london(w["start"]).strftime("%H:%M"),
                             "end":     _to_london(w["end"]).strftime("%H:%M"),
                             "current": w["current"]} for w in own],
            })
        return tiers

    def _tariff_sides_payload(self, export_rate_now_p):
        """The import and export tariffs, each with its bands, for the dashboards.

        Names come from the account's own agreements (the Kraken ledger), so the
        page says "Octopus Flux Import", not a product code, and never a tariff
        the house has left.
        """
        try:
            fin = self.octopus.get_account_financials() if self.octopus else None
        except Exception:                               # noqa: BLE001
            fin = None
        fin = fin or {}
        evidence = self.store.get("flux_account_evidence") or {}
        out = {}
        for side, fin_key, now_fn in (("import", "elec", self._flux_import_band_p),
                                      ("export", "export", self._flux_export_band_p)):
            ledger = fin.get(fin_key) or {}
            agreed = evidence.get(side) or {}
            tiers  = self._band_tiers(side)
            now_p  = now_fn() if tiers else None
            if side == "export" and not tiers:
                now_p = round(float(export_rate_now_p), 4) if export_rate_now_p else None
            out[f"{side}_side"] = {
                "name":         ledger.get("display_name") or "",
                "tariff_code":  ledger.get("tariff_code") or agreed.get("tariff_code") or "",
                "banded":       bool(tiers),
                "now_p":        now_p,
                "tiers":        tiers,
                "valid_from":   evidence.get(f"{side}_valid_from") or "",
            }
        return out

    def menuOpenDashboard(self):
        """Menu: Open the unified Dashboards hub in the default browser.

        Routes to the Dashboards plugin's hub rather than the internal outage
        page on WEB_DASHBOARD_PORT, which still runs. Falls back to that page
        if INDIGO_URL is not configured.

        The hub is opened where the Dashboards plugin publishes it, under
        /public/dashboards, with no key in the address: the page gets its own
        key from the Dashboards plugin on first load, as it does when that
        plugin's own menu opens it. Until the 06-12-2026 review this opened the
        copy under /static with a full-control API key in the address, which
        stayed in the server browser's history.

        Note: this opens the browser on the Indigo SERVER. If the Indigo
        client is running on a different Mac, the dashboard will appear on
        the server's screen, not the client's. The address is also logged so
        it can be clicked from the event log on any client.
        """
        if INDIGO_URL:
            base = INDIGO_URL.rstrip("/")
            url_open = url_log = f"{base}/public/dashboards/index.html"
        else:
            # The internal dashboard binds to loopback unless widened, so ask
            # for the URL that actually works rather than assembling one that
            # looks right and refuses the connection.
            url_open = self._dashboard_url()
            url_log  = url_open.split("?", 1)[0]   # never log the token
        log(f"[Menu] Dashboards: {url_log}")
        try:
            import webbrowser
            opened = webbrowser.open(url_open, new=2)
            if not opened:
                log("[Menu] Could not auto-open browser - open the URL above manually",
                    level="WARNING")
        except Exception as exc:
            log(f"[Menu] Browser launch failed ({exc}) - open the URL above manually",
                level="WARNING")
        return True

    def menuShowDashboardAccess(self):
        """Menu: report where the internal dashboard is listening and how to reach it.

        The token is logged here deliberately. It is the only way to get it onto
        a phone or a tablet, the log is local, and a token nobody can find is a
        dashboard nobody can open.
        """
        bind = self._resolve_dashboard_bind()
        if bind == DASHBOARD_BIND_LOOPBACK:
            log(f"[Web] Dashboard is listening on 127.0.0.1:{WEB_DASHBOARD_PORT} "
                f"- this machine only.")
            log(f"[Web] Open it here: http://127.0.0.1:{WEB_DASHBOARD_PORT}/")
            log("[Web] The Dashboards plugin's energy and cost pages reach it "
                "through a server-side proxy, so they work either way.")
            log("[Web] To reach it from another device, set 'Dashboard access' to "
                "'Whole network' in this plugin's config. A token is already "
                "generated and will be required.")
        else:
            log(f"[Web] Dashboard is listening on ALL interfaces, port "
                f"{WEB_DASHBOARD_PORT}, and requires a token.")
            log(f"[Web] Open it here: {self._dashboard_url()}")
            log("[Web] That link sets a cookie on first use, so the token only "
                "needs pasting once per browser.")
        return True
