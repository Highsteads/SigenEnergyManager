#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_menus.py
# Description: The plugin menu items and action callbacks of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The plugin menu items and action callbacks of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 6 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(MenusActionsMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_menus.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class MenusActionsMixin:
    def actionReviewDayRateExportBlock(self, action):
        """Preview normal Flux without today's block, or clear a reviewed false block.

        Never forces export or writes inverter registers. The ordinary supervisor
        re-plans with all reserves, commitments, prices and window limits intact.
        A dated confirmation prevents a saved action clearing future days blindly.
        """
        with self._state_lock:
            props = action.props
            today = _local_today_str()
            preview = _as_bool(props.get("previewOnly", True))
            if not preview and (not _as_bool(props.get("confirmed", False))
                                or props.get("reviewDate", "") != today):
                return json.dumps({"ok": False, "reason": "Confirm the review with today's local date."})
            if not self._flux_armed():
                return json.dumps({"ok": False, "reason": "Flux is not armed."})
            owner = self._flux_other_owner()
            if owner:
                return json.dumps({"ok": False, "reason": owner})
            if not self.modbus or not self.modbus.connected:
                return json.dumps({"ok": False, "reason": "The inverter is not connected."})
            if self.modbus.read_ems_mode() != 0x02:
                return json.dumps({"ok": False, "reason": "The inverter must be confirmed in Self Consumption first."})
            observation = self._flux_observation()
            if observation is None:
                return json.dumps({"ok": False, "reason": "Fresh inverter readings are unavailable."})
            observed, observed_at = observation
            inputs = self._flux_inputs(observed, observed_at)
            decision = _flux_strategy.plan(_replace(inputs, day_rate_import_today=False))
            result = {"ok": True, "preview": preview, "blocked": self._day_rate_import_today(),
                      "mode": decision.mode, "reason": decision.reason,
                      "soc_pct": observed["batterySoc"],
                      "planned_kwh": decision.planned_kwh,
                      "protect_soc_pct": decision.protect_soc_pct,
                      "household_floor_pct": decision.household_floor_pct,
                      "discharge_limit_w": decision.discharge_limit_w,
                      "margin_p": decision.margin_p}
            if not preview and self._day_rate_import_today():
                self.pluginPrefs["dayRateImportDate"] = ""
                self.savePluginPrefs()
                self.store["remote_ems_mode_seen"] = (0x02, time.time())
                self.store["flux_applied_key"] = None
                log("[Flux] Today's day-rate export block was cleared after a manual review. "
                    "Normal Flux planning will decide whether to sell, keeping its reserves and 7pm stop.")
                result["cleared"] = True
            else:
                result["cleared"] = False
            return json.dumps(result)

    # ================================================================
    # Indigo Action Callbacks
    # ================================================================

    # The three store keys _flux_preempt writes. A force action that then fails
    # puts them back (review 06-12-2026, finding 127).
    _FLUX_PREEMPT_KEYS = ("flux_manual_preempt", "flux_manual_preempt_at",
                          "flux_preempted_at")

    def _flux_preempt_before(self):
        """What the Flux stand-down keys hold now, for _manual_force_failed."""
        return {key: self.store.get(key) for key in self._FLUX_PREEMPT_KEYS}

    def _manual_force_failed(self, what, before):
        """A manual force action that did not take: say so, and let Flux back in.

        Review 06-12-2026, finding 127. The action stood Flux down BEFORE its
        write (it must: see _flux_preempt) and, when the write then failed, said
        nothing and left Flux out for the five-minute stand-down with nothing in
        its place. The stand-down is put back as it was. Flux still waits its
        usual few clear ticks before it claims, and the manager has the inverter
        meanwhile, as it would have had anyway.

        WHAT IS KNOWN, AND NO MORE (audit of batch D). Each force command is
        several writes: Remote EMS on, a mode, one or two limits. A False says
        one of them failed, not which, so a mode or a limit may already be set.
        The line said "Nothing was changed", which was a guess. With nothing
        else driving the inverter, Self Consumption is written again here (it
        resets the mode and both limits) and, if that is not confirmed either,
        the per-tick hand-back retry asks until it is. Where something was
        already running it is left alone: it is still what the flags describe,
        and the register check that runs every minute puts its mode and limits
        back. Only with no connection at all is it certain nothing was sent.
        """
        for key, value in before.items():
            if value is None:
                self.store.pop(key, None)
            else:
                self.store[key] = value
        flux = "The Flux controller is not held back by it."
        if not self.modbus:
            log(f"[Action] {what} did not take effect: the plugin has no connection "
                f"to the inverter. Nothing was sent. {flux}", level="WARNING")
            return
        head = (f"[Action] {what} did not take effect: the inverter refused the "
                f"command or did not answer. The command is several writes and some "
                f"of them may have reached the inverter before it failed.")
        if self._inverter_in_use():
            log(f"{head} What was running before is still the plugin's to drive, and "
                f"its register check, which runs every minute, puts the mode and the "
                f"limits back. {flux}", level="WARNING")
            return
        try:
            confirmed = bool(self.modbus.set_self_consumption())
        except Exception:                                    # noqa: BLE001
            confirmed = False
        if confirmed:
            log(f"{head} Self Consumption was written again and the inverter "
                f"confirmed it. {flux}", level="WARNING")
            return
        self.store["vpp_handback_pending"] = True
        log(f"{head} Self Consumption was asked for again and the inverter did not "
            f"confirm that either, so it is asked again on every tick until it "
            f"answers. {flux}", level="WARNING")

    def actionForceGridImport(self, action):
        """Action: Force immediate grid import. Clamps to the bounds the ConfigUI
        labels promise (power 0..inverterMaxKw, target SOC 10..100%)."""
        with self._state_lock:
            # v5.71.1: same rule as the queued import — a grid charge inside a paid
            # export window forfeits the premium, and it also sets export_active
            # False beneath a state machine that is still driving the export, so the
            # store would then disagree with the inverter. Refused rather than
            # silently held, because this one has a person behind it who deserves an
            # answer. Pause the manager first if the window really must be overridden.
            _vpp_state = self.store.get("vpp_state", VPP_IDLE)
            if _vpp_state in (VPP_PRE_CHARGING, VPP_ACTIVE):
                log(f"[Action] Force grid import REFUSED - a VPP window is "
                    f"{_vpp_state} and importing now would forfeit the export "
                    f"premium. Pause the manager first if you need to override it.",
                    level="WARNING")
                return
            # A person has asked for this, so Flux lets go BEFORE the write, not
            # after. See _flux_preempt: discovering the manual action on the next
            # supervisor pass would mean reading back registers this action had
            # just set and "correcting" them.
            flux_before = self._flux_preempt_before()
            self._flux_preempt("a Force Grid Import action")
            props      = action.props
            inv_max_kw = _as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0)
            power_kw   = min(max(0.0, _as_float(props.get("powerKw"), inv_max_kw)), inv_max_kw)
            target_soc = min(max(10.0, _as_float(props.get("targetSocPct"), 80.0)), 100.0)
            log(f"[Action] Force grid import: {power_kw:.1f}kW to {target_soc:.0f}% SOC")
            cutoff = min(target_soc + 3.0, 100.0)
            if self.modbus and self._force_charge(int(power_kw * 1000), cutoff):
                was_exporting = bool(self.store.get("export_active"))
                self.store["import_active"]     = True
                self.store["import_target_soc"] = target_soc
                self.store["export_active"]     = False
                self._set_import_cutoff(cutoff)
                _note_export_stopped(self, was_exporting)
            else:
                self._manual_force_failed("Force Grid Import", flux_before)

    def actionForceExport(self, action):
        """Action: Force immediate grid export at the DNO cap (test).

        night_export sets the battery DISCHARGE limit; grid export itself is capped
        automatically by the inverter's commissioned DNO limit (no grid-export
        setpoint is written). So the powerKw field sets the discharge HEADROOM —
        default = inverter max, which exports the full DNO allocation; a lower value
        limits how hard the battery can discharge (grid export then = headroom minus
        house load). The field used to be ignored entirely (always inverter max)."""
        with self._state_lock:
            flux_before = self._flux_preempt_before()
            self._flux_preempt("a Force Grid Export action")
            inv_max_kw  = _as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0)
            power_kw    = min(max(0.0, _as_float(action.props.get("powerKw"), inv_max_kw)),
                              inv_max_kw)
            discharge_w = int(power_kw * 1000)
            log(f"[Action] Force export: discharge limit {power_kw:.1f}kW "
                f"(grid export auto-capped at the DNO limit)")
            if self.modbus and self.modbus.night_export(discharge_w):
                if self.store.get("import_active"):
                    self._restore_import_cutoff()          # v5.100.0
                was_exporting = bool(self.store.get("export_active"))
                self.store["export_active"]  = True
                self.store["import_active"]  = False
                _note_export_started(self, was_exporting)
            else:
                self._manual_force_failed("Force Grid Export", flux_before)

    def actionForceDaytimeExport(self, action):
        """Action: Force PV-first grid export (mode 0x05) for hardware validation.

        Lets us confirm the inverter's real 0x05 behaviour before trusting it in
        an unattended VPP window: with PV above the DNO cap the grid should hold
        ~4 kW sourced from PV (battery flat / charging from surplus); below the
        cap the battery should top the export up to 4 kW. Watch home_status /
        the inverter device states after firing. Reverts via Set Self-Consumption
        (or the manager's next tick) — pause the manager first to hold it.
        """
        with self._state_lock:
            flux_before = self._flux_preempt_before()
            self._flux_preempt("a Force Daytime Export action")
            inv_max_w = int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000)
            log("[Action] Force daytime export: mode 0x05 (Discharge PV First) - test")
            if self.modbus and self.modbus.daytime_export(inv_max_w):
                was_exporting = bool(self.store.get("export_active"))
                self.store["export_active"] = True
                self.store["import_active"] = False
                _note_export_started(self, was_exporting)
            else:
                self._manual_force_failed("Force Daytime Export", flux_before)

    def actionSetSelfConsumption(self, action):
        """Action: Return to self-consumption mode."""
        with self._state_lock:
            self._flux_preempt("a Set Self-Consumption action")
            log("[Action] Set self-consumption mode")
            if self.modbus:
                # The answer is read (review 06-12-2026, finding 78). It was thrown
                # away and the flags cleared whatever it was, so a write that failed
                # left a forced import or export running with nothing at action
                # level to say so. The flags are still cleared, which is what lets
                # the per-tick hand-back retry and the verify pass put it right.
                confirmed = bool(self.modbus.set_self_consumption())
                if self.store.get("import_active"):
                    self._restore_import_cutoff()          # v5.100.0
                was_exporting = bool(self.store.get("export_active"))
                self.store["import_active"] = False
                self.store["export_active"] = False
                if not confirmed:
                    self.store["vpp_handback_pending"] = True
                    log("[Action] Set Self-Consumption was not confirmed by the "
                        "inverter, so it may still be in the mode it was in. It is "
                        "asked again on every tick until it answers.", level="WARNING")
                _note_export_stopped(self, was_exporting)
            else:
                log("[Action] Set Self-Consumption was not sent: the plugin has no "
                    "connection to the inverter.", level="WARNING")

    def actionReturnToLocalEms(self, action):
        """Action: Disable Remote EMS and return to local inverter control."""
        with self._state_lock:
            # Remote EMS is about to be DISABLED, which takes the registers the
            # executor holds its claim over out from under it. Let go first.
            self._flux_preempt("a Return to Local EMS action")
            log("[Action] Return to local EMS control")
            if self.modbus:
                confirmed = bool(self.modbus.return_to_local())   # finding 78
                if self.store.get("import_active"):
                    self._restore_import_cutoff()          # v5.100.0
                was_exporting = bool(self.store.get("export_active"))
                self.store["import_active"] = False
                self.store["export_active"] = False
                if not confirmed:
                    log("[Action] Return to Local EMS was not confirmed by the "
                        "inverter, so remote control may still be switched on. Run "
                        "the action again once the inverter is answering.",
                        level="WARNING")
                _note_export_stopped(self, was_exporting)
            else:
                log("[Action] Return to Local EMS was not sent: the plugin has no "
                    "connection to the inverter.", level="WARNING")

    def actionPauseManager(self, action):
        """Action: Pause battery manager (hands the inverter back to
        self-consumption, then stops the manager acting — see
        _set_manager_paused)."""
        with self._state_lock:
            self._set_manager_paused(True, "Pause action")

    def actionResumeManager(self, action):
        """Action: Resume battery manager."""
        with self._state_lock:
            self._set_manager_paused(False, "Resume action")

    def actionRefreshForecast(self, action):
        """Action: Manual solar forecast refresh (Open-Meteo)."""
        # v5.45.0: unlocked — the fetch runs outside the lock by design and
        # the stamp write is a scalar dict op.
        log("[Action] Manual solar forecast refresh")
        self._refresh_forecast(force=True)
        self.store["last_forecast"] = time.time()

    def actionRefreshOctopus(self, action):
        """Action: Manual Octopus rates refresh."""
        # v5.45.0: unlocked — see actionRefreshForecast.
        log("[Action] Manual Octopus rates refresh")
        self._refresh_octopus_rates(force=True)
        self.store["last_octopus"] = time.time()

    # ================================================================
    # Indigo Menu Callbacks
    # ================================================================

    def menuRefreshAll(self):
        """Menu: Force refresh solar forecast + Octopus + re-evaluate manager.

        Takes no lock of its own (since v5.45.0). The two fetches go to the
        network on this callback's thread, each bounded by its own timeout, and
        must not hold _state_lock while they wait. _evaluate_manager takes the
        lock itself, so the manager still never runs on two threads at once.
        """
        log("[Menu] Refresh All: fetching solar forecast, Octopus and re-evaluating...")
        # v5.45.0: no outer lock — the fetches run unlocked by design and
        # _evaluate_manager is self-locking, so holding the lock here would
        # just stall callbacks behind two HTTP fetches for no protection.
        self._refresh_forecast(force=True)
        self.store["last_forecast"] = time.time()
        self._refresh_octopus_rates(force=True)
        self.store["last_octopus"] = time.time()
        self._evaluate_manager()
        self.store["last_manager"] = time.time()
        log("[Menu] Refresh All complete")
        return True

    def menuShowStatus(self):
        """Menu: Log current manager status to event log."""
        from datetime import datetime as _dt
        now_str  = _dt.now().strftime("%H:%M:%S")
        capacity = _as_float(self.pluginPrefs.get("batteryCapacityKwh"), 35.04)

        inv   = self._find_device("sigenergyInverter")
        mgr   = self._find_device("batteryManager")
        fcast = self._find_device("solarForecast")
        tarif = self._find_device("tariffMonitor")

        log("[Status] ======= Live Status: " + now_str + " =======")

        # --- Battery ---
        if inv:
            soc_pct  = float(inv.states.get("batterySoc", 0))
            soc_kwh  = soc_pct / 100.0 * capacity
            batt_w   = int(inv.states.get("batteryPowerWatts", 0))
            modbus   = inv.states.get("modbusConnected", "False")
            if batt_w > 50:
                batt_str = f"Charging {batt_w}W"
            elif batt_w < -50:
                batt_str = f"Discharging {abs(batt_w)}W"
            else:
                batt_str = "Idle"
            log(f"[Status] Battery:  {soc_pct:.1f}% SOC  |  {soc_kwh:.1f} kWh stored  |  {batt_str}"
                f"  |  Modbus: {'OK' if modbus == 'True' else 'OFFLINE'}")
        else:
            log("[Status] Battery:  No inverter device found", level="WARNING")

        # --- Solar & Grid & Home ---
        # Forecast reads depend only on fcast — hoisted out of the `if inv:`
        # block so the Tomorrow line at the bottom can't hit an unassigned
        # fcst_tmrw when a forecast device exists but no inverter does.
        # Use remainingTodayKwh (now -> dusk), NOT correctedTodayKwh
        # (whole-day forecast) — same double-count bug as the Today
        # Energy Summary, fixed here at the same time.
        fcst_remain  = fcast.states.get("remainingTodayKwh", "?") if fcast else "?"
        fcst_tmrw    = fcast.states.get("correctedTomorrowKwh", "?") if fcast else "?"
        if inv:
            pv_w    = int(inv.states.get("pvPowerWatts", 0))
            grid_w  = int(inv.states.get("gridPowerWatts", 0))
            home_w  = int(inv.states.get("homePowerWatts", 0))
            ems     = inv.states.get("emsWorkMode", "Unknown")
            grid_str = f"Exporting {abs(grid_w)}W" if grid_w < -50 else (
                       f"Importing {grid_w}W" if grid_w > 50 else "Idle (grid)")
            # None for a figure with no reading since midnight (batch H, point 9):
            # shown in words, and never added up as 0.
            pv_today   = self._day_kwh("pv_daily_kwh")
            imp_today  = self._day_kwh("grid_import_daily_kwh")
            exp_today  = self._day_kwh("grid_export_daily_kwh")
            home_today = self._day_kwh("home_daily_kwh")

            def _kwh(value):
                return "not known yet" if value is None else f"{value:.2f} kWh"
            try:
                remain_val          = float(fcst_remain)
                fcst_expected_total = round(pv_today + max(0.0, remain_val), 1)
                fcst_remain_str     = f"{remain_val:.1f}"
            except (ValueError, TypeError):
                fcst_expected_total = "?"
                fcst_remain_str     = str(fcst_remain)
            log(f"[Status] Solar:    {pv_w}W now  |  {_kwh(pv_today)} today"
                f"  |  {fcst_remain_str} kWh forecast remaining  |  {fcst_expected_total} kWh expected total")
            log(f"[Status] Grid:     {grid_str}  |  Import today {_kwh(imp_today)}"
                f"  |  Export today {_kwh(exp_today)}")
            log(f"[Status] Home:     {home_w}W now  |  {_kwh(home_today)} today"
                f"  |  EMS mode: {ems}")

        # --- Tariff ---
        if tarif:
            t_name = tarif.states.get("tariffActive", "?")
            t_rate = tarif.states.get("rateToday", "?")
            t_tmrw = tarif.states.get("rateTomorrow", "?")
            log(f"[Status] Tariff:   {t_name}  |  Today {t_rate}p/kWh  |  Tomorrow {t_tmrw}p/kWh")

        # --- Manager decision ---
        if mgr:
            action   = mgr.states.get("currentAction", "unknown")
            reason   = mgr.states.get("currentReason", "")
            viable   = mgr.states.get("dawnViable", "")
            soc_dawn = mgr.states.get("socAtDawn", "?")
            sched    = mgr.states.get("importScheduledTime", "")
            log(f"[Status] Manager:  {action}  |  {reason}")
            _dawn_txt = f"{soc_dawn} kWh" if str(soc_dawn).strip() else "not forecast just now"
            log(f"[Status] Dawn:     Viable {_dawn_viable_words(viable)}  |  SOC at dawn {_dawn_txt}"
                + (f"  |  Import scheduled {sched}" if sched else ""))

        # --- Tomorrow ---
        if fcast:
            log(f"[Status] Tomorrow: {fcst_tmrw} kWh solar forecast")

        log("[Status] =============================================")
        return True

    def menuShowDailyHistory(self):
        """Menu: Log last 7 days from daily_history.json."""
        path = os.path.join(self.data_dir, "daily_history.json")
        if not os.path.exists(path):
            log("[History] No daily_history.json found yet", level="WARNING")
            return True

        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except Exception as e:
            log(f"[History] Cannot read daily_history.json: {e}", level="ERROR")
            return True

        recent = records[-7:] if len(records) >= 7 else records
        log(f"[History] Last {len(recent)} days:")
        for r in reversed(recent):
            import_flag = " IMPORT" if r.get("import_events", 0) > 0 else ""
            export_flag = f" exports={r['export_events']}" if r.get("export_events", 0) > 0 else ""
            vpp_flag    = " VPP" if r.get("vpp_event") else ""
            log(
                f"  {r['date']}  PV={r.get('pv_kwh', 0):.1f}kWh "
                f"(fcst={r.get('pv_forecast_kwh', 0):.1f}) "
                f"Import={r.get('grid_import_kwh', 0):.2f} "
                f"Export={r.get('grid_export_kwh', 0):.2f} "
                f"Home={r.get('home_kwh', 0):.1f} "
                f"SOC {r.get('min_soc', 0):.0f}-{r.get('peak_soc', 0):.0f}%"
                f"{import_flag}{export_flag}{vpp_flag}"
            )
        return True

    def menuShowSolarOverflowShadow(self):
        """Log recent log-only SOC-target pacing and tariff-baseline evidence.

        v5.106.0: the header and every row name the targets the record itself
        carries. The old wording said "90% live vs 95%" whatever the file held,
        which read as a live experiment for the fortnight the experiment was
        dead.
        """
        path = os.path.join(self.data_dir, "daily_history.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except (OSError, ValueError) as exc:
            log(f"[Shadow] No completed-day comparison available: {exc}", level="WARNING")
            return True

        rows = [r for r in records if r.get("solar_overflow_shadow")][-21:]
        if not rows:
            log("[Shadow] No completed-day comparison available yet - first row is written at midnight")
            return True
        log(f"[Shadow] SOC-target pacing / Tracker vs Agile baseline ({len(rows)} days)")
        for row in reversed(rows):
            s = row["solar_overflow_shadow"]
            tariff = s.get("tariff_baseline", {})
            export = float(s.get("estimated_export_foregone_kwh", 0.0) or 0.0)
            soc = s.get("observed_end_soc_pct")
            tracker = tariff.get("tracker_cost_gbp")
            agile = tariff.get("agile_cost_gbp")
            costs = (f"Tracker \u00a3{tracker:.2f} / Agile \u00a3{agile:.2f}"
                     if tracker is not None and agile is not None else
                     f"tariff coverage incomplete ({tariff.get('missing_price_slots', 0)} import slots)")
            samples = int(s.get("samples", 0) or 0)
            live_pct   = s.get("live_target_pct")
            shadow_pct = s.get("shadow_target_pct")
            pair = (f"{live_pct:g}% live vs {shadow_pct:g}%"
                    if live_pct is not None and shadow_pct is not None else "targets not recorded")
            # A zero-sample day must say which kind of zero it is. Rows written
            # before v5.106.0 carry no reason and are marked as such rather than
            # reported as a clean nothing-to-report.
            if samples:
                verdict = (f"the stricter target withheld ~{export:.2f}kWh of export")
            else:
                reason = str(s.get("skipped_reason") or "")
                verdict = ("no comparison ran - " + reason if reason else
                           "no comparison ran (no reason recorded - pre-v5.106.0 row)")
            log(
                f"[Shadow] {row.get('date', '?')}: {pair}, samples={samples}; "
                f"{verdict}; end SOC={soc if soc is not None else '?'}%; "
                f"evening import={s.get('observed_evening_import_kwh', 0):.2f}kWh; {costs}"
            )
        log("[Shadow] Tariff figures hold import timing constant; they are not an Agile battery-dispatch forecast.")
        return True

    def menuShowBankFirstReport(self):
        """Log the last 21 days of the bank-first record.

        clip_boundary_minutes is the column that matters: zero on every small day
        means holding export back cost nothing measurable. Anything else means the
        threshold is too high and should come down.
        """
        path = os.path.join(self.data_dir, "daily_history.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except (OSError, ValueError) as exc:
            log(f"[BankFirst] No completed-day record available: {exc}", level="WARNING")
            return True

        rows = [r for r in records if r.get("bank_first")][-21:]
        if not rows:
            log("[BankFirst] No completed-day record yet - the first row is written at midnight")
            return True

        log(f"[BankFirst] Daytime export hold, last {len(rows)} days")
        log("[BankFirst] date        fcst  small  held   withheld  peakSOC  >=95m  >=99m  clip  arm")
        for row in reversed(rows):
            b = row["bank_first"]
            held = int(b.get("minutes_held", 0))
            # v5.106.0: the FIRST classification and the forecast it was made from,
            # falling back to the 23:59 pair on rows written before those existed.
            # The midnight values describe the end of the day, so a day held all
            # morning and promoted at tea time printed as "no" and read as a day
            # the hold never touched.
            _first_small = b.get("first_classified_small")
            _small = _first_small if _first_small is not None else b.get("classified_small")
            _fcst  = b.get("first_classified_from_kwh")
            if _fcst is None:
                _fcst = b.get("classified_from_kwh", 0.0)
            log(f"[BankFirst] {row.get('date', '?'):<10} "
                f"{float(_fcst or 0.0):5.1f}  "
                f"{('yes' + ('*' if b.get('promoted_local') else '')) if _small else 'no ':<5} "
                f"{held // 60}h{held % 60:02d}m  "
                f"{float(b.get('export_withheld_kwh', 0.0)):7.2f}  "
                f"{float(b.get('peak_soc_pct', 0.0)):6.1f}  "
                f"{int(b.get('minutes_soc_ge_95', 0)):5d}  "
                f"{int(b.get('minutes_soc_ge_99', 0)):5d}  "
                f"{int(b.get('clip_boundary_minutes', 0)):4d}  "
                f"{int(b.get('arm_minutes', 0)):3d}")
        _clip = sum(int(r["bank_first"].get("clip_boundary_minutes", 0)) for r in rows)
        _held = sum(float(r["bank_first"].get("export_withheld_kwh", 0.0)) for r in rows)
        if _clip == 0:
            log(f"[BankFirst] No clip-boundary minutes across {len(rows)} days - holding "
                f"export back cost nothing measurable. {_held:.1f} kWh delayed, not lost.")
        else:
            log(f"[BankFirst] {_clip} clip-boundary minutes across {len(rows)} days - solar "
                f"was being thrown away with the battery full. Lower the kWh threshold.",
                level="WARNING")
        _promoted = [r["date"] for r in rows if r["bank_first"].get("promoted_local")]
        if _promoted:
            log(f"[BankFirst] Held then released as the forecast rose on {len(_promoted)} "
                f"day(s) ({', '.join(_promoted)}) - marked * above. Since v5.106.0 that "
                f"needs the forecast to clear the threshold by "
                f"{BANK_FIRST_PROMOTE_MARGIN_KWH:.0f} kWh, not by any amount.")
        return True

    def menuShowPlan(self):
        """Menu: log the plan ahead, in sentences (5.152.0)."""
        self._forward_plan_refresh()
        payload = self.get_dashboard_plan()
        for line in payload.get("sentences") or []:
            log(f"[Plan] {line}")
        if payload.get("heldBecause"):
            log(f"[Plan] This is the last plan that could be made. A newer one is "
                f"waiting because {payload['heldBecause']}.")
        if payload.get("standingAside"):
            log(f"[Plan] Right now the Flux controller is standing aside: "
                f"{payload['standingAside']}.")
        return True

    def menuShowSolarShape(self):
        """Menu: log the solar forecast's time-of-day table (5.152.0)."""
        if _solar_shape is None or not self.forecast:
            log("[Solar] The time-of-day table is not available: the solar forecast "
                "is not running.", level="WARNING")
            return True
        log("[Solar] Each forecast figure now counts for the hour that ends at its "
            "timestamp, which is the hour Open-Meteo means by it.")
        factors, days = self.forecast.get_shape_summary()
        for line in _solar_shape.describe(factors, days):
            log(f"[Solar] {line}")
        return True

    def menuShowTariffRates(self):
        """Menu: Log current Tracker/Go/Flux rates from cached Octopus data."""
        rates = self.latest_rates_data
        if not rates:
            log("[Tariff] No rates cached yet - run Refresh All first", level="WARNING")
            return True

        tariff_info = rates.get("tariff_info", {})
        tracker     = rates.get("tracker", {})
        go          = rates.get("go", {})
        flux        = rates.get("flux", {})

        flexible = rates.get("flexible", {})

        log(f"[Tariff] Active tariff: {tariff_info.get('display_name', '?')} "
            f"({tariff_info.get('tariff_key', '?')})")

        # Flexible Octopus (flat rate — no TOU windows)
        if flexible.get("today_p") is not None:
            log(f"[Tariff] Flexible: {flexible['today_p']:.2f}p/kWh (flat rate, no cheap window)")

        # Tracker (shown if available, e.g. when user is on Tracker or monitoring it)
        today_p    = tracker.get("today_p")
        tomorrow_p = tracker.get("tomorrow_p")
        if today_p is not None:
            log(f"[Tariff] Tracker today: {today_p:.2f}p/kWh" +
                (f"  tomorrow: {tomorrow_p:.2f}p/kWh" if tomorrow_p is not None else
                 "  tomorrow: not yet published"))
        else:
            log("[Tariff] Tracker: not available (suspended or not active)")

        if go:
            log(f"[Tariff] Go: off-peak={go.get('cheap_p', '?')}p "
                f"({go.get('cheap_start', '?')}-{go.get('cheap_end', '?')}) "
                f"standard={go.get('standard_p', '?')}p")
        if flux:
            log(f"[Tariff] Flux: off-peak={flux.get('cheap_p', '?')}p "
                f"({flux.get('cheap_start', '?')}-{flux.get('cheap_end', '?')}) "
                f"peak={flux.get('peak_p', '?')}p "
                f"standard={flux.get('standard_p', '?')}p")
        return True

    def menuShowSavingSessions(self):
        """Menu: what Octopus is offering, and whether we are actually in it.

        REPORT ONLY. It forces a fresh poll, and joining happens only as a side
        effect of that poll when the owner has ticked automatic opt-in. There is
        deliberately no "join now" button here: one decision, one owner. A status
        menu that quietly commits the account to a session would be a second route
        to the same irreversible act, and the two would drift.
        """
        if log_startup_banner:
            log_startup_banner(self.pluginId, self.pluginDisplayName, self.pluginVersion)
        if not self.octopus:
            log("[SavingSessions] No Octopus account is configured.", level="WARNING")
            return
        auto = _as_bool(self.pluginPrefs.get("savingSessionAutoJoin"), False)
        drive = _as_bool(self.pluginPrefs.get("savingSessionExport"), False)
        log(f"[SavingSessions] Automatic opt-in: {'ON' if auto else 'off'}   "
            f"Drive the battery: {'ON' if drive else 'off'}")
        try:
            data = self.octopus.get_saving_sessions(force=True)
        except Exception as exc:                                    # noqa: BLE001
            log(f"[SavingSessions] Fetch failed: {exc}", level="WARNING")
            return
        if not data:
            log("[SavingSessions] Could not read the account - see the warnings above.",
                level="WARNING")
            return

        tokens = data.get("token_balance")
        log(f"[SavingSessions] Campaign joined: "
            f"{'YES' if data.get('has_joined') else 'NO'}   "
            f"Happy Hour tokens: {'not reported' if tokens is None else tokens}")

        now_utc = datetime.now(timezone.utc)
        tz      = _london_tz()
        upcoming = [e for e in (data.get("events") or [])
                    if e.get("end_at") and e["end_at"] > now_utc]
        if not upcoming:
            log("[SavingSessions] No sessions announced.")
            return
        for e in upcoming:
            start = e["start_at"].astimezone(tz) if tz else e["start_at"]
            end   = e["end_at"].astimezone(tz)   if tz else e["end_at"]
            log(f"[SavingSessions]   {start.strftime('%a %d %b %H:%M')}"
                f"-{end.strftime('%H:%M')}  "
                f"{(e.get('direction') or 'UNKNOWN').replace('_', ' ').title():<18} "
                f"{e.get('reward_per_kwh_points', 0)} pts/kWh "
                f"(~{_points_to_pence(e.get('reward_per_kwh_points', 0)):.1f}p/kWh)  "
                f"{'OPTED IN' if e.get('joined') else 'not opted in'}"
                + (f"  [{e['capacity']}]" if e.get("capacity") else ""))
        refused = self.store.get("saving_sessions_join_refused") or []
        if refused:
            log(f"[SavingSessions] Previously refused and not retried: "
                f"{', '.join(str(x) for x in refused)}")

    def menuShowTodaySummary(self):
        """Menu: Log a human-readable summary of today's energy data."""
        today   = datetime.now().strftime("%d-%b-%Y")
        # None for a figure with no reading since midnight (batch H, point 9).
        pv      = self._day_kwh("pv_daily_kwh")
        imp     = self._day_kwh("grid_import_daily_kwh")
        exp     = self._day_kwh("grid_export_daily_kwh")
        home    = self._day_kwh("home_daily_kwh")
        peak    = self.store.get("peak_soc", 0.0)
        low     = self.store.get("min_soc", 100.0)
        vpp_exp = self.store.get("vpp_last_export_kwh")      # None when not known

        def _kwh(value):
            return "not known yet" if value is None else f"{value:.2f} kWh"
        had_vpp = self.store.get("had_vpp_today", False) or self.store.get("vpp_active", False)

        inv         = self._find_device("sigenergyInverter")
        current_soc = float(inv.states.get("batterySoc", 0)) if inv else 0.0
        ems_mode    = inv.states.get("emsWorkMode", "Unknown") if inv else "Unknown"
        pv_now      = inv.states.get("pvPowerWatts", "0") if inv else "0"
        grid_now    = inv.states.get("gridPowerWatts", "0") if inv else "0"

        mgr      = self._find_device("batteryManager")
        action   = mgr.states.get("currentAction", "Unknown") if mgr else "Unknown"
        reason   = mgr.states.get("currentReason", "") if mgr else ""
        viable   = mgr.states.get("dawnViable", "") if mgr else ""
        soc_dawn = mgr.states.get("socAtDawn", "?") if mgr else "?"

        fcast         = self._find_device("solarForecast")
        # correctedTodayKwh is the WHOLE-day bias-corrected forecast.  For the
        # "remaining today" line we need remainingTodayKwh which the forecast
        # module computes as the sum from now -> dusk.  Using
        # correctedTodayKwh here caused a real double-count bug surfaced on
        # 12-May-2026 (87.8 kWh expected total for a 14.25 kWp array — physically
        # impossible).  fcst_today retained for compatibility but not used in
        # the summary line below.
        fcst_today    = fcast.states.get("correctedTodayKwh",  "?") if fcast else "?"  # noqa: F841 — retained for compatibility (see comment above)
        fcst_remain   = fcast.states.get("remainingTodayKwh", "?") if fcast else "?"
        fcst_tmrw     = fcast.states.get("correctedTomorrowKwh", "?") if fcast else "?"

        tariff  = self._find_device("tariffMonitor")
        t_name  = tariff.states.get("tariffActive", "?") if tariff else "?"
        t_rate  = tariff.states.get("rateToday", "") if tariff else ""
        t_tmrw  = tariff.states.get("rateTomorrow", "") if tariff else ""

        import_note = ("  (self-sufficient - no grid draw)"
                       if imp is not None and imp < 0.05 else "")
        export_note = (f"  (VPP contribution: {vpp_exp:.2f} kWh)"
                       if had_vpp and vpp_exp is not None and vpp_exp > 0 else "")
        rate_str    = (f" at {t_rate}p/kWh" if t_rate else "")
        tmrw_str    = (f"  |  tomorrow: {t_tmrw}p" if t_tmrw else "  |  tomorrow: TBD")

        log(f"[Today] ======= Energy Summary: {today} =======")
        try:
            remaining_val  = float(fcst_remain)
            expected_total = round(pv + max(0.0, remaining_val), 1)
            remain_str     = f"{remaining_val:.1f}"
        except (ValueError, TypeError):
            expected_total = "?"
            remain_str     = str(fcst_remain)
        log(f"[Today] Solar generation:    {_kwh(pv)}  (+{remain_str} kWh remaining = {expected_total} kWh expected total)")
        log(f"[Today] Home consumption:    {_kwh(home)}")
        log(f"[Today] Grid import:         {_kwh(imp)}{import_note}")
        log(f"[Today] Grid export:         {_kwh(exp)}{export_note}")
        log(f"[Today] Battery SOC now:     {current_soc:.0f}%  "
            f"(peak {peak:.0f}%,  low {low:.0f}%)")
        log(f"[Today] EMS mode:            {ems_mode}")
        log(f"[Today] Manager action:      {action}")
        if reason:
            log(f"[Today] Reason:              {reason}")
        _dawn_txt = f"{soc_dawn} kWh" if str(soc_dawn).strip() else "not forecast just now"
        log(f"[Today] Dawn viability:      {_dawn_viable_words(viable)}  |  SOC at dawn: {_dawn_txt}")
        log(f"[Today] Tariff:              {t_name}{rate_str}{tmrw_str}")
        log(f"[Today] Tomorrow forecast:   {fcst_tmrw} kWh solar expected")
        log(f"[Today] Live:                PV {pv_now} W  |  Grid {grid_now} W")
        if had_vpp:
            vpp_state = self.store.get("vpp_state", "idle")
            if self.store.get("vpp_active"):
                ongoing = self._vpp_export_so_far()
                log("[Today] VPP:                 ACTIVE ("
                    + ("export so far not known yet" if ongoing is None
                       else f"{ongoing:.2f} kWh exported so far") + ")")
            else:
                log("[Today] VPP:                 Completed  ("
                    + ("amount exported not known" if vpp_exp is None
                       else f"{vpp_exp:.2f} kWh exported")
                    + f")  state: {vpp_state}")
        log("[Today] =============================================")
        return True

    def menuToggleDebug(self):
        """Menu: Toggle debug logging on/off."""
        self.debug = not self.debug
        self.pluginPrefs["showDebugInfo"] = self.debug
        _save_prefs_now(self, "The debug logging setting")   # findings 81 and 90
        state = "ENABLED" if self.debug else "disabled"
        log(f"[Menu] Debug logging {state}")
        return True

    def menuSelfTest(self):
        """Menu: Run a quick health check across every subsystem.

        Logs a single block summarising secrets resolution, Modbus connect,
        Octopus auth, Open-Meteo reachability and Axle auth.  Each line is
        an explicit OK/FAIL so configuration problems surface without log
        digging.  Read-only — no side effects beyond a fresh forecast/rates
        fetch and a Modbus connect check.
        """
        # Estate convention: every diagnostic menu dumps the full plugin-info
        # banner first, so one log block carries environment AND results
        # (same extras as showPluginInfo — one source of truth).
        if log_startup_banner:
            log_startup_banner(
                self.pluginId, self.pluginDisplayName, self.pluginVersion,
                extras=[("Timestamps in Log:", "ON" if self.timestamp_enabled else "OFF")])
        log("=" * 56)
        log("Plugin self-test")
        log("=" * 56)

        # Secrets
        secrets_status = []
        for name, value in (
            ("OCTOPUS_API_KEY",       OCTOPUS_API_KEY),
            ("OCTOPUS_ACCOUNT",       OCTOPUS_ACCOUNT),
            ("OCTOPUS_MPAN",          OCTOPUS_MPAN),
            ("OCTOPUS_SERIAL",        OCTOPUS_SERIAL),
            ("OCTOPUS_EXPORT_MPAN",   OCTOPUS_EXPORT_MPAN),
            ("OCTOPUS_EXPORT_SERIAL", OCTOPUS_EXPORT_SERIAL),
            ("OCTOPUS_GAS_MPRN",      OCTOPUS_GAS_MPRN),
            ("OCTOPUS_GAS_SERIAL",    OCTOPUS_GAS_SERIAL),
            ("AXLE_API_KEY",          AXLE_API_KEY),
            ("PUSHOVER_USER_TOKEN",   PUSHOVER_USER_TOKEN),
            ("SIGENERGY_IP",        SIGENERGY_IP),
            ("LATITUDE",            SITE_LATITUDE),
            ("LONGITUDE",           SITE_LONGITUDE),
        ):
            secrets_status.append(
                f"  {name:<22}: {'SET' if value not in (None, '') else 'missing (using PluginConfig or default)'}"
            )
        log("Secrets (from IndigoSecrets.py):")
        for line in secrets_status:
            log(line)

        # Modbus
        log("Modbus inverter:")
        if not self.modbus:
            log("  FAIL - Modbus not initialised (no inverter IP configured)",
                level="ERROR")
        else:
            try:
                # Under _state_lock: connect() closes and replaces the shared
                # socket, which must not interleave with an in-flight tick read.
                with self._state_lock:
                    ok = bool(self.modbus.connected) or self.modbus.connect()
                if ok and self.modbus.connected:
                    inv = self.latest_inverter_data or {}
                    soc = inv.get("batterySoc", "unknown")
                    log(f"  OK - connected, SOC {soc}%")
                else:
                    log("  FAIL - cannot connect to inverter", level="ERROR")
            except Exception as exc:
                log(f"  FAIL - {exc}", level="ERROR")

        # Octopus
        log("Octopus API:")
        if not self.octopus or not self.octopus.api_key:
            log("  SKIP - no Octopus API key configured")
        else:
            try:
                t = self.octopus.get_current_tariff(force=False)
                if t:
                    log(f"  OK - tariff {t.get('display_name', 'unknown')} "
                        f"({t.get('tariff_code', '')})")
                else:
                    log("  FAIL - could not detect tariff (auth or network)",
                        level="ERROR")
            except Exception as exc:
                log(f"  FAIL - {exc}", level="ERROR")

        # Open-Meteo
        log("Open-Meteo forecast:")
        try:
            data = self.latest_forecast_data
            if data and data.get("correctedTomorrowKwh") is not None:
                log(f"  OK - tomorrow {data.get('correctedTomorrowKwh', 0):.1f} kWh "
                    f"(cache age {data.get('cache_age_hours', 0):.1f}h)")
            else:
                log("  WARN - no forecast cached yet - try Menu > Refresh All Data Now",
                    level="WARNING")
        except Exception as exc:
            log(f"  FAIL - {exc}", level="ERROR")

        # Axle
        log("Axle VPP:")
        if not self.axle:
            log("  SKIP - Axle integration disabled or no API key")
        else:
            try:
                event = self.axle.get_next_event()
                if event:
                    start = _local_time(event["start_time"], "%H:%M %d/%m")
                    log(f"  OK - next event {start} ({event.get('import_export')})")
                else:
                    log("  OK - connected, no event scheduled")
            except Exception as exc:
                log(f"  FAIL - {exc}", level="ERROR")

        # Pushover
        log("Pushover plugin:")
        try:
            po = indigo.server.getPlugin("io.thechad.indigoplugin.pushover")
            if po and po.isEnabled():
                user = self._resolve_pushover_user()
                log(f"  OK - plugin enabled, user token "
                    f"{'set' if user else 'NOT SET'}")
            else:
                log("  WARN - Pushover plugin not enabled (storm/VPP alerts skipped)",
                    level="WARNING")
        except Exception as exc:
            log(f"  WARN - {exc}", level="WARNING")

        log("=" * 56)
        log("Self-test complete.")
        return True

    def menuShowPowerCutLog(self):
        """Menu: Show the last 20 grid-status transitions from the in-memory log."""
        events = self.store.get("power_cut_events", []) or []
        if not events:
            log("[PowerCut] No grid outages have been observed since plugin start.")
            return True
        log("=" * 56)
        log("Power cut log - last 20 grid-status transitions")
        log("=" * 56)
        for ev in events[-20:]:
            log(f"  {ev}")
        log("=" * 56)
        return True

    # -------------------------------------------------------------------------
    # Menu handlers
    # -------------------------------------------------------------------------

    def showPluginInfo(self, valuesDict=None, typeId=None):
        extras = [("Timestamps in Log:", "ON" if self.timestamp_enabled else "OFF")]
        if log_startup_banner:
            log_startup_banner(self.pluginId, self.pluginDisplayName, self.pluginVersion, extras=extras)
        else:
            indigo.server.log(f"{self.pluginDisplayName} v{self.pluginVersion}")
            for label, value in extras:
                indigo.server.log(f"  {label} {value}")

    def menuToggleTimestamps(self, valuesDict=None, typeId=None):
        self.timestamp_enabled = not self.timestamp_enabled
        self.pluginPrefs["timestampEnabled"] = self.timestamp_enabled
        _save_prefs_now(self, "The log timestamp setting")   # findings 81 and 90
        if self._ts_filter:
            self._ts_filter.enabled = self.timestamp_enabled
        state = "ON" if self.timestamp_enabled else "OFF"
        indigo.server.log(f"[{self.pluginDisplayName}] Timestamps in Log -> {state}")
        return True
