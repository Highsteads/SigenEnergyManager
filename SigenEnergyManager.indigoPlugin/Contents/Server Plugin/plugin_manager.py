#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_manager.py
# Description: The battery decision engine methods of the Plugin class: evaluation, decision, snapshots and bank-first metrics, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The battery decision engine methods of the Plugin class: evaluation, decision, snapshots and bank-first metrics, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 12 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(ManagerMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_manager.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class ManagerMixin:
    # ================================================================
    # Manager Evaluation
    # ================================================================

    def _evaluate_manager(self):
        # v5.45.0: the ENTIRE evaluate/verify/act path runs under the lock —
        # a register-verify racing an action callback (e.g. Pause) could
        # otherwise re-assert a stale mode. Control trades a few locked
        # seconds per minute for serialisation; the bulk I/O lives elsewhere.
        with self._state_lock:
            return self._evaluate_manager_impl()

    def _hold_dawn_forecast(self, dev):
        """Blank dawnViable and socAtDawn while the manager is not evaluating.

        5.145.2. Paused, or holding because the inverter has stopped answering,
        the manager returns before it makes a decision, so both states kept the
        last answer for as long as the hold lasted (CliveS, 10-Nov-2026: blank
        rather than keep the last answer). Written once, when the hold starts,
        not every tick. The flag makes /api/status forget the old decision's
        dawn figures too; the next evaluation clears it.
        """
        self.store["dawn_forecast_held"] = True
        if not dev:
            return
        if (str(dev.states.get("dawnViable", "") or "").strip()
                or str(dev.states.get("socAtDawn", "") or "").strip()):
            dev.updateStatesOnServer([
                {"key": "dawnViable", "value": ""},
                {"key": "socAtDawn",  "value": ""},
            ])

    def _evaluate_manager_impl(self):
        """Run the battery manager decision engine and act on the result.

        Orchestrates:
          1. resolve power-cut lockout state (and toggle lockout-cleared event)
          2. compute VPP energy reserve
          3. build the immutable ManagerSnapshot
          4. apply seasonal + storm overrides
          5. evaluate the manager
          6. log on action change / heartbeat
          7. verify persistent inverter registers
          8. act on the decision
          9. push device state
        """
        if not self.latest_inverter_data:
            return

        # Staleness guard: during a Modbus outage the last-known-good snapshot
        # is deliberately kept for display, but the MANAGER must not act on a
        # frozen SOC for hours — at reconnect the first writes would be based
        # on arbitrarily old data. Hold evaluation once the snapshot exceeds
        # ~3 poll intervals + 60s.
        read_at = self.latest_inverter_data.get("_read_at", 0.0)
        if read_at:
            poll_s  = getattr(self, "modbus_poll_s", MODBUS_POLL_INTERVAL)
            max_age = 3 * poll_s + 60
            age     = time.time() - read_at
            if age > max_age:
                dev = self._find_device("batteryManager")
                if dev and dev.states.get("managerStatus") != "Modbus offline - holding":
                    log(f"[Manager] Inverter data {age:.0f}s stale - holding "
                        f"evaluation until Modbus recovers", level="WARNING")
                    dev.updateStateOnServer("managerStatus",
                                            value="Modbus offline - holding")
                self._hold_dawn_forecast(dev)
                return

        # Manager paused (Pause action or sigen_manager_paused variable): stay
        # completely hands-off the inverter.  Skipping evaluate/verify/act here is
        # what makes pause a real control rather than a cosmetic label.  The
        # inverter was returned to self-consumption on the pause transition (see
        # _set_manager_paused); self-heal the device label so a restart-while-
        # paused shows "Paused".
        if self.store.get("manager_paused", False):
            dev = self._find_device("batteryManager")
            if dev and dev.states.get("managerStatus") != "Paused":
                dev.updateStateOnServer("managerStatus", value="Paused")
            self._hold_dawn_forecast(dev)
            return

        # 0. VPP OVER-RUN BACKSTOP (v5.62.0). An active window is ended by exactly
        #    ONE path — _poll_vpp -> _apply_vpp_event — and the manager below will
        #    re-drive ACTION_VPP_EXPORT every tick for as long as `vpp_active` is
        #    True, on nothing but that boolean. It never looks at the clock. So
        #    ANY failure that stops the poll reaching its end test leaves 4 kW
        #    pouring out of the battery against a 1% discharge floor with nothing
        #    to stop it: `axleEnabled` unticked mid-window, the token cleared so
        #    `self.axle` is None, a raise before the ACTIVE branch, or the VPP tick
        #    task dying while the manager lives. v5.61.1 fixed the specific cause
        #    that fired on 11-Aug-2026 (reading the NEXT event's end_time), but the
        #    single point of failure remained — so this is the second, independent
        #    guard: manager cadence, no network, no prefs, no Axle.
        #    It can only ever act in a state that is ALREADY wrong (past our own
        #    stored end), so it cannot cut a legitimate window short: the primary
        #    path stops at end+2min and this waits VPP_OVERRUN_GRACE beyond that.
        self._check_vpp_overrun()

        soc_pct = self.latest_inverter_data.get("batterySoc", 0.0)

        # 1. Power cut lockout (SOC- and forecast-aware — see _resolve_export_lockout).
        #    The solar-refill release needs the energy balance, which normally isn't
        #    built until step 3, so inside a lockout window we build a provisional
        #    snapshot first purely to obtain it. Neither call touches the
        #    inverter or the disk; the build only keeps the event-cover entries
        #    in the store up to date (and may log a [Cover] line once), so both
        #    are safe to repeat. A lockout window is a rare state — outside one,
        #    normal ticks pay nothing for this.
        lockout_balance = None
        if self._power_cut_window_active():
            try:
                provisional = self._build_manager_snapshot(
                    soc_pct, bool(self.pluginPrefs.get("exportEnabled", False)), 0.0,
                )
                lockout_balance = self.manager._calculate_24h_balance(provisional)
            except Exception as exc:
                # Never let the release calculation break the lockout itself —
                # balance=None simply falls back to the flat SOC floor.
                log(f"[PowerCut] Could not build balance for the solar-refill "
                    f"release ({exc!r}) - falling back to the SOC floor",
                    level="WARNING")
        export_enabled = self._resolve_export_lockout(soc_pct, lockout_balance)

        # 2. VPP reserve
        vpp_reserved_kwh = self._compute_vpp_reserved_kwh()

        # 3. Build snapshot
        self._update_pv_tracking()          # v5.90.0: the day's own evidence, first
        snapshot = self._build_manager_snapshot(
            soc_pct, export_enabled, vpp_reserved_kwh,
        )

        # 4. Seasonal + storm overrides (mutates snapshot)
        self._apply_seasonal_override(snapshot)
        self._apply_storm_override(snapshot, soc_pct)

        # 5. Evaluate
        decision = self.manager.evaluate(snapshot)
        # v5.90.0: today's need as the balance saw it, for the device state.
        try:
            self.store["need_today_kwh"] = self.manager._calculate_24h_balance(snapshot).need_24h_kwh
        except Exception as exc:
            self.logger.debug(f"[Manager] need_today_kwh not recorded: {exc}")
        self.latest_decision = decision
        self.store["dawn_forecast_held"] = False
        self._record_solar_overflow_shadow(snapshot, decision)
        self._record_bank_first_metrics(snapshot, decision, soc_pct)

        # 6. Log if action changed or heartbeat
        self._log_manager_decision(decision, snapshot, soc_pct)
        self._note_import_hold(decision)
        try:
            self._note_cheap_window_result()
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Overnight] cheap-window note failed: {exc!r}")

        # 7 + 8. Verify and act — UNLESS the Flux supervisor is holding the
        # inverter. This is the whole of the "no overlay that fights the old
        # manager" rule, and it is one branch on purpose.
        #
        # Both of the passes below would fight a live Flux claim, in different
        # ways and within a minute of each other:
        #   * _verify_ems_registers reads back the mode and the two power limits,
        #     compares them against what the STORE flags imply, and "corrects"
        #     anything else. A Flux charge (0x03 with a sized limit) looks exactly
        #     like drift to it, because no store flag says otherwise;
        #   * _act_on_decision's anti-oscillation hold would keep re-driving its
        #     own idea of the import, and its SELF_CONSUMPTION branch would issue
        #     a hand-back nobody asked for.
        # So while Flux owns the registers the manager still EVALUATES — the
        # decision, the device state, the shadow metrics and the logs all carry on
        # — and simply does not touch the hardware. The moment Flux lets go, the
        # next evaluation acts as it always did, including the stuck-mode recovery
        # that puts a strange mode back to self consumption.
        if self._flux_owns_control():
            # Somebody may have taken priority since the supervisor last looked —
            # a VPP window opening, a storm landing, an import starting. Release
            # HERE, inside the same locked evaluation, rather than leaving it to
            # the next supervisor tick: a paid export window must not wait a tick
            # plus a manager cycle (up to 70 seconds of it) for Flux to notice.
            owner = self._flux_other_owner()
            if owner:
                self._flux_release(f"pre-empted by {owner}", preempted=True)
            if self._flux_owns_control():
                if self.store.get("cheap_window_import_active"):
                    self._forget_cheap_window_import(
                        "it can plan the cheap window again")
                self.store["manager_hands_off_reason"] = (
                    "the Flux supervisor holds the inverter")
                self._update_manager_device(decision, snapshot)
                self._publish_flood_preview(snapshot, decision)
                return
        self.store["manager_hands_off_reason"] = ""
        self._check_pv_first_charge()
        self._verify_ems_registers()
        # 8a. NO TARIFF YET. Straight after a restart the first manager tick runs
        #    before the first Octopus refresh, and _build_tariff_data then fell
        #    back to Tracker (UNKNOWN since 5.124.0) — so on Flux (or Go, or Agile)
        #    the first plan of every restart was a flat-rate plan (seen live 17-Sep-2026: "tariff=tracker"
        #    at 11:23, 11:25 and 12:50, each a restart). Everything above still runs (Flux pre-emption,
        #    the device state); only the hardware ACTION waits for the tariff, up to
        #    TARIFF_WAIT_S; after that, carry on as before rather than never
        #    managing the battery because Octopus is down.
        if self._tariff_pending():
            self._update_manager_device(decision, snapshot)
            return

        self._act_on_decision(decision)

        # 9. Push device state
        self._update_manager_device(decision, snapshot)

        # 10. Publish the flood-export gate preview for the openmeteo advisory so it
        #     reports the SAME gate the manager acts on (single source of truth — stops
        #     the advisory re-deriving and drifting; see the 23/24-Jun-2026 case).
        self._publish_flood_preview(snapshot, decision)

    def _tariff_pending(self):
        """True while the first Octopus tariff read after a restart is still awaited.

        Starts the clock the first time it is asked with no tariff, and stays True
        for TARIFF_WAIT_S. After that it answers False even with no tariff, so the
        manager carries on rather than never managing the battery because Octopus
        is down. The clock resets once a tariff arrives.

        One clock for both of its callers (5.134.1). The import-hold alert runs a
        step before the hardware guard, so with a clock of its own in the guard
        only, the first plan after a restart — made with no tariff yet — sent
        "Battery import held tonight: the tariff 'unknown' is not recognised" while
        the Octopus read was three seconds away (24-Oct-2026, 10:11:03; the tariff
        arrived as Flux at 10:11:13).
        """
        _ti = (self.latest_rates_data or {}).get("tariff_info")
        # A failed first read is no tariff either (5.152.5): on 20-Dec-2026 the read
        # straight after a reboot failed before the network was up, and the planner
        # took the "Unknown" it returned as a tariff and sent "Battery import held
        # tonight". It now waits for the retries, one and three minutes later.
        if _ti and not _ti.get("fetch_failed"):
            self.store["tariff_wait_since"] = None
            return False
        waited_since = self.store.get("tariff_wait_since")
        if waited_since is None:
            self.store["tariff_wait_since"] = waited_since = time.time()
            log("[Manager] Waiting for the first Octopus tariff refresh before "
                "acting, so the first plan after a restart uses the real tariff.")
        return time.time() - waited_since < TARIFF_WAIT_S

    def _note_import_hold(self, decision):
        """Say, once a day, that tomorrow needed a grid import and none could be priced.

        v5.100.0. The planner now HOLDS on self-consumption when it has no Agile
        rates to plan from, when the published slots do not cover a charge, or when
        the tariff is unrecognised — instead of importing 10 kW blind. A hold that
        looks exactly like "24h sufficient" is the one way that change could hide a
        broken Octopus connection until the bill, so: a WARNING in the event log
        (Log_Error_Watch collects it) and one Pushover a day at normal priority.
        """
        if not getattr(decision, "import_held", False):
            return
        # No tariff yet, straight after a restart: the hold is the planner waiting
        # for its prices, not a fault. Say nothing, and leave today unstamped so a
        # real hold later today still reports. If the wait runs out with Octopus
        # still unread, this falls through and reports it — that one is real.
        if self._tariff_pending():
            return
        today = _london_today().isoformat()
        if self.store.get("import_hold_noted_date") == today:
            return
        self.store["import_hold_noted_date"] = today
        log(f"[Manager] Grid import HELD - {decision.reason}", level="WARNING")
        kwh = float(getattr(decision, "import_kwh", 0.0) or 0.0)
        why = str(getattr(decision, "import_held_why", "") or "no price could be found")
        if str(getattr(decision, "import_purpose", "") or "") == "reserve":
            # v5.101.0: the power-cut reserve on Agile is bought through the same
            # planner, so it can be held for the same reasons — but it is a
            # different thing to tell someone about.
            title = "Battery reserve top-up held"
            body  = (
                f"The battery is on course to be below its power-cut reserve by dawn, "
                f"about {kwh:.0f} kWh short, but the plugin could not price a grid "
                f"top-up: {why}. Until it can, the battery keeps what it has and the "
                f"house draws from the grid as it needs to. Check the Octopus "
                f"connection and the plugin log."
            )
        else:
            title = "Battery import held tonight"
            # A fixed-band tariff (Flux, Go, iGo, iFlux) knows its times without a
            # fetch, so its hold is not a lost connection and must not say so (18-Oct-2026:
            # a planner fault sent "check the Octopus connection" with the feed working).
            _key = str(((getattr(self, "latest_rates_data", None) or {}).get("tariff_info")
                        or {}).get("tariff_key") or "")
            _where = ("Check the plugin log." if fixed_tou_window(_key)
                      else "Check the Octopus connection and the plugin log.")
            body  = (
                f"Tomorrow needs about {kwh:.0f} kWh more than the battery and the solar "
                f"forecast can supply, but the plugin could not price a grid import: "
                f"{why}. Until it can, the house draws from the grid as it needs to, "
                f"which costs the daytime rate instead of a cheaper overnight one. "
                f"{_where}"
            )
        self._send_pushover(title, body)

    def _record_bank_first_metrics(self, snapshot, decision, soc_pct):
        """Measure what the bank-first hold did today. Never touches control.

        Three jobs, all of them measurement:
          1. Classify the day SMALL from the latest COMPLETE forecast FOR TODAY, and
             keep that classification in step with the forecast for as long as one
             keeps arriving — in EITHER direction. A partial or failed fetch reads
             low, and reading low is exactly when you want to keep the kWh, so a
             degraded reading changes nothing; but a good one always wins, however
             many came before it. (05-Sep-2026: this used to arm SMALL once and never
             clear — a day whose first post-midnight fetch read 31.0 kWh stayed
             "small" all day even after later fetches revised it to 46.0 and
             48.4 kWh, and cost 101 minutes of clipped solar on the 46.0 kWh day.)
          2. Count the hold: samples, minutes, and the export actually withheld,
             obtained by re-running the gate against a copy of the snapshot with the
             feature switched off. The 0.0-means-off contract is what makes that
             counterfactual a one-scalar change rather than a second code path.
          3. Count the MEASURED cost. clip_boundary_minutes is the number that decides
             whether this feature is free: minutes with export pinned at the DNO cap
             and the battery no longer taking anything, which is the state in which PV
             is being thrown away. It reads the meter, not the forecast, and it fires
             whether the cause is a full battery or a BMS taper.

        Wrapped whole: analysis must be invisible to the control path.
        """
        try:
            store = self.store
            # Establish every counter up front. __init__ seeds them, but an
            # accumulators.json written by a version that predates this feature
            # restores a partial store, and a counter that only materialises when its
            # event fires reads as "never happened" and as "not measured" in exactly
            # the same way. They must be distinguishable.
            for _key, _default in (
                ("bank_first_blocked_samples",   0),
                ("bank_first_withheld_kwh",      0.0),
                ("bank_first_first_block_local", ""),
                ("bank_first_released_local",    ""),
                ("bank_first_minutes_soc_ge_95", 0),
                ("bank_first_minutes_soc_ge_99", 0),
                ("bank_first_clip_boundary_min", 0),
                ("bank_first_arm_minutes",       0),
                ("bank_first_first_arm_local",   ""),
                ("bank_first_peak_surplus_kw",   0.0),
                ("bank_first_small_latched",     False),
                ("bank_first_first_class_kwh",   None),
                ("bank_first_first_class_small", None),
                ("bank_first_first_class_local", ""),
                ("bank_first_promoted_local",    ""),
                ("bank_first_latched_small_kwh",   None),
                ("bank_first_latched_small_local", ""),
            ):
                store.setdefault(_key, _default)

            local_now = _to_london(snapshot.now)
            today_str = local_now.strftime("%Y-%m-%d")

            # ── 1. the day classification ───────────────────────────────────
            if store.get("bank_first_latch_date") != today_str:
                store["bank_first_latch_date"]    = today_str
                store["bank_first_small_latched"] = False
                # The day's own first verdict, cleared with the latch it describes.
                # Leaving these behind would file yesterday's classification against
                # today, which is the shape of bug this block already carries a
                # paragraph about.
                store["bank_first_first_class_kwh"]   = None
                store["bank_first_first_class_small"] = None
                store["bank_first_first_class_local"] = ""
                store["bank_first_promoted_local"]    = ""
                store["bank_first_latched_small_kwh"]   = None
                store["bank_first_latched_small_local"] = ""
            max_kwh = min(float(snapshot.solar_overflow_bank_first_max_kwh or 0.0),
                          SOLAR_OVERFLOW_BANK_FIRST_KWH_MAX)
            status  = str(self.latest_forecast_data.get("forecastStatus", ""))
            raw_kwh = float(snapshot.raw_today_kwh or 0.0)
            # The forecast must be FOR today. Between local midnight and the first
            # fetch of the new day, latest_forecast_data still holds YESTERDAY's
            # totals while today_str has already rolled — checked via fc_date below.
            fc_date = str(self.latest_forecast_data.get("forecastDate", ""))
            # Re-derive the classification from the freshest complete, correctly-dated
            # fetch every time one lands — never freeze on the first. This USED to be
            # a one-way arm-to-SMALL-only latch (comment above this block, before
            # 05-Sep-2026, called that "the safe direction"), and it was not: the
            # overnight fetch for 04-Sep read 31.0 kWh, armed the day SMALL, and never
            # cleared when the forecast was later revised to 46.0 kWh — a genuinely
            # big day held for its whole length, 101 minutes of it spent clipping
            # solar at the DNO cap with the battery already full. A partial, failed,
            # or wrong-day fetch leaves the stored value exactly where it was — that
            # is what stops one bad reading deciding the afternoon — but any COMPLETE
            # fetch for today, in either direction, updates it.
            #
            # v5.106.0 — AND THE SYMMETRY INTRODUCED THE MIRROR FAULT. Promotion
            # now needs a MARGIN; demotion still does not.
            #
            # 14-Sep-2026: the day armed SMALL at 08:00 on a raw 37.4 kWh, the
            # 08:50 fetch read 40.7, that cleared the 40.0 threshold by 0.7, the
            # hold released at 08:52 after 47 minutes and 0.001 kWh withheld, and
            # 14.9 kWh went to the grid between 09:30 and 15:00 while the battery
            # was capped at ~1.1 kW. The day delivered 36.43 kWh — below even the
            # pre-jump figure — and peaked at 90.3% against a 95% target.
            #
            # A threshold with no margin is being asked to resolve a difference
            # smaller than the signal's own noise. MEASURED from six days of
            # plugin logs (10-15 Sep 2026, 06:00-15:00): the raw forecast wanders
            # a median 5.7 kWh across the morning, max 9.0, and its largest single
            # upward step is a median 3.0 kWh, max 7.4. So 0.7 kWh is noise, and
            # ONLY a margin can tell it from a revision. Same lesson as the one
            # that moved this gate off a 1.0 kWh margin in the first place.
            #
            # One-sided, because the errors are: holding export on a day that
            # turns out big costs a little late export, and on this estate
            # clip_boundary_minutes has been 0 on every held day. Releasing it on
            # a day that turns out small costs 13-18p on every kWh sold and bought
            # back. Demotion therefore stays immediate — the cheap direction needs
            # no evidence — and 04-Sep's genuine 31.0 -> 46.0 revision still
            # promotes, because 46.0 clears 40.0 + 5.0.
            if (max_kwh > 0.0 and status.upper().startswith("OK")
                    and fc_date == today_str and raw_kwh > 0.0):
                was_small = bool(store.get("bank_first_small_latched", False))
                promote_at = max_kwh + BANK_FIRST_PROMOTE_MARGIN_KWH
                if was_small:
                    # Already holding: only a forecast clear of the noise releases it.
                    still_small = raw_kwh < promote_at
                else:
                    still_small = raw_kwh < max_kwh
                if was_small and not still_small:
                    store["bank_first_promoted_local"] = local_now.strftime("%H:%M")
                    log(f"[BankFirst] Day reclassified as big - forecast {raw_kwh:.1f} kWh "
                        f"clears the {max_kwh:.0f} kWh threshold by more than the "
                        f"{BANK_FIRST_PROMOTE_MARGIN_KWH:.0f} kWh the forecast normally "
                        f"wanders in a morning, so daytime export is released")
                # v5.106.0: keep the FIRST classification of the day and the forecast
                # it was made from. The daily record used to publish only the latch as
                # it stood at 23:59 plus latest_forecast_data's todayKwh at that same
                # moment, under the names `classified_small` and `classified_from_kwh`
                # — so a day classified small at 08:00 on 37.4 kWh and promoted at
                # 08:52 was filed as "classified_small: false, classified_from_kwh:
                # 41.3", which is neither the verdict that governed the morning nor
                # the number it was reached from. 14-Sep-2026 read exactly that way.
                # v5.111.3: record the forecast the latch now in force was set
                # from. The opening log line used to print the LIVE forecast beside
                # the threshold, and on 20-09-2026 that read "today's forecast 40.5
                # kWh is below the 40.0 kWh cap-saturation threshold" — a sentence a
                # reader can see is false. The day had been classified small at 00:05
                # on 39.9 kWh and the forecast had drifted up by the time the hold
                # engaged at 08:00. Captured on the TRANSITION, where `still_small`
                # was reached through `raw_kwh < max_kwh`, so "below the threshold" is
                # true of this figure by construction rather than by luck.
                if still_small and not was_small:
                    store["bank_first_latched_small_kwh"]   = round(raw_kwh, 2)
                    store["bank_first_latched_small_local"] = local_now.strftime("%H:%M")
                if store.get("bank_first_first_class_kwh") is None:
                    store["bank_first_first_class_kwh"]   = round(raw_kwh, 2)
                    store["bank_first_first_class_small"] = still_small
                    store["bank_first_first_class_local"] = local_now.strftime("%H:%M")
                store["bank_first_small_latched"] = still_small

            # ── 2. the hold ─────────────────────────────────────────────────
            if getattr(decision, "bank_first_holding", False):
                store["bank_first_blocked_samples"] = int(
                    store.get("bank_first_blocked_samples", 0)) + 1
                if not store.get("bank_first_first_block_local"):
                    store["bank_first_first_block_local"] = local_now.strftime("%H:%M")
                # What the legacy gate would have exported this minute. Same balance,
                # same physics, one scalar different — so any divergence is the gate
                # under test and nothing else.
                legacy = copy.copy(snapshot)
                legacy.solar_overflow_bank_first_max_kwh = 0.0
                legacy.bank_first_small_latched          = False
                shadow = self.manager._check_solar_overflow(
                    legacy, self.manager._calculate_24h_balance(legacy))
                if shadow is not None:
                    store["bank_first_withheld_kwh"] = float(
                        store.get("bank_first_withheld_kwh", 0.0)
                    ) + float(shadow.export_kw) * MANAGER_EVAL_INTERVAL / 3600.0
            # v5.111.1: stamp a RELEASE only when the gate was actually consulted and
            # let the day through. "Not holding" used to be enough, and it covers the
            # case where an earlier gate refused and bank-first never ran — which on
            # 19-09-2026 stamped released_local as 08:31 at SOC 36% against a 95%
            # gate, on a day that reached 79% and exported nothing before 16:00. The
            # four-week review reads this field.
            elif (int(store.get("bank_first_blocked_samples", 0)) > 0
                  and not store.get("bank_first_released_local")
                  and getattr(decision, "bank_first_state", BANK_FIRST_NOT_ASKED)
                      == BANK_FIRST_RELEASED):
                store["bank_first_released_local"] = local_now.strftime("%H:%M")

            # ── 3. the measured cost ────────────────────────────────────────
            inv        = self.latest_inverter_data or {}
            grid_w     = float(inv.get("gridPowerWatts", 0.0) or 0.0)
            batt_w     = float(inv.get("batteryPowerWatts", 0.0) or 0.0)
            max_exp_w  = float(snapshot.max_export_kw or 0.0) * 1000.0
            surplus_w  = max(0.0, float(snapshot.pv_watts) - float(snapshot.house_load_watts))

            if soc_pct >= 95.0:
                store["bank_first_minutes_soc_ge_95"] = int(
                    store.get("bank_first_minutes_soc_ge_95", 0)) + 1
            if soc_pct >= 99.0:
                store["bank_first_minutes_soc_ge_99"] = int(
                    store.get("bank_first_minutes_soc_ge_99", 0)) + 1

            # Export pinned at the cap AND the battery idle (not absorbing, and not
            # discharging: a Flux peak or VPP export also leaves batt_w under 200,
            # because discharge is negative) AND the battery high enough that it is the
            # battery, not the house, that stopped taking it. The battery bound is the
            # test that keeps a battery sale out. The PV term is only a cross-check:
            # house_load_watts is derived as pv + grid - batt (sigenergy_modbus), so on
            # live data it reduces to batt_w >= -300 and adds nothing to the bound.
            export_w = max(0.0, -grid_w)
            if (max_exp_w > 0.0 and export_w >= max_exp_w - 100.0
                    and -200.0 < batt_w < 200.0 and soc_pct >= 97.0
                    and float(snapshot.pv_watts)
                        >= float(snapshot.house_load_watts) + export_w - 300.0):
                store["bank_first_clip_boundary_min"] = int(
                    store.get("bank_first_clip_boundary_min", 0)) + 1

            # Arming: minutes in which the MEASURED surplus could actually fill the
            # export cable. Recorded now, consulted by a later stage — a day that has
            # never armed has never demonstrated that exporting early protects
            # anything.
            if max_exp_w > 0.0 and surplus_w >= max_exp_w:
                store["bank_first_arm_minutes"] = int(
                    store.get("bank_first_arm_minutes", 0)) + 1
                if not store.get("bank_first_first_arm_local"):
                    store["bank_first_first_arm_local"] = local_now.strftime("%H:%M")

            if surplus_w / 1000.0 > float(store.get("bank_first_peak_surplus_kw", 0.0)):
                store["bank_first_peak_surplus_kw"] = round(surplus_w / 1000.0, 2)

        except Exception as exc:
            self.logger.debug(f"[BankFirst] metrics sample skipped: {exc!r}")

    def _shadow_target_pct(self):
        """The SOC target the pacing shadow compares the LIVE target against.

        v5.106.0. Defaults to SOLAR_OVERFLOW_SHADOW_TARGET_SOC_PCT and is only
        meaningful when it differs from the live target — see
        _record_solar_overflow_shadow for why that is now checked rather than
        assumed.
        """
        return _as_float(self.pluginPrefs.get("solarOverflowShadowTargetSoc"),
                         SOLAR_OVERFLOW_SHADOW_TARGET_SOC_PCT)

    def _record_solar_overflow_shadow(self, snapshot, live_decision):
        """Accumulate an alternative-target pacing estimate without changing control.

        The physics, sufficiency and DNO gates are deliberately identical to the
        live decision.  Only the charge pacing target changes.  The delta is an
        estimate of export foregone / charge retained during this one-minute
        evaluation interval; it is not an assertion about end-of-day SOC or PV
        curtailment, both of which depend on later weather and inverter behaviour.

        v5.106.0 — THIS RAN ZERO TIMES BETWEEN 31-Aug AND 15-Sep-2026. It was
        written as a fixed 90-versus-95 experiment and guarded with
        `abs(live_target - 90.0) > 0.01: return`, which was the right instinct
        (never label a different comparison 90/95) with no handling of the
        obvious consequence: the experiment it guarded was the argument for
        moving the live target to 95, so the moment that argument WON, the guard
        fired on every tick for ever. `samples` sat at 0 on every daily record
        from 1-Sep onward and nothing said why, while the block went on
        reporting the hardcoded literals `live_target_pct: 90.0` /
        `shadow_target_pct: 95.0` — a comparison that was not being made,
        described with numbers that were no longer true.

        So the pair is now read, not assumed, and the skip reason is recorded.
        A shadow equal to the live target is not an experiment and is reported
        as such rather than silently producing zeroes.
        """
        self.store["shadow_skip_reason"] = ""
        if not bool(self.pluginPrefs.get("solarOverflowShadowEnabled", True)):
            self.store["shadow_skip_reason"] = "disabled in Configure"
            return
        if snapshot.storm_active or live_decision.action != ACTION_SOLAR_OVERFLOW:
            return          # not a skip worth reporting — most ticks are not overflow
        live_pct   = float(snapshot.solar_overflow_target_pct)
        shadow_pct = float(self._shadow_target_pct())
        if abs(live_pct - shadow_pct) <= 0.01:
            # Not a fault, but it must not read as one. Without this the block is
            # indistinguishable from the bug above: zero samples, no explanation.
            self.store["shadow_skip_reason"] = (
                f"shadow target {shadow_pct:.0f}% equals the live target - "
                "nothing to compare")
            return
        try:
            balance = self.manager._calculate_24h_balance(snapshot)
            shadow_snapshot = copy.copy(snapshot)
            shadow_snapshot.solar_overflow_target_pct = shadow_pct
            shadow = self.manager._check_solar_overflow(shadow_snapshot, balance)
            if shadow is None:
                self.store["shadow_skip_reason"] = "shadow pacing returned no decision"
                return
            # Sign convention, stated because it inverted when the live target
            # moved: the LOWER SOC target is the one that exports more, so the
            # foregone export is always (looser export - stricter export). Taking
            # `live - shadow` was only correct while live was the looser of the
            # two, and would have clamped silently to 0.0 for ever once it wasn't.
            live_kw   = float(live_decision.export_kw)
            shadow_kw = float(shadow.export_kw)
            looser_kw, stricter_kw = ((live_kw, shadow_kw) if live_pct < shadow_pct
                                      else (shadow_kw, live_kw))
            export_delta_kw = max(0.0, looser_kw - stricter_kw)
            self.store["shadow_95_export_foregone_kwh"] += (
                export_delta_kw * MANAGER_EVAL_INTERVAL / 3600.0
            )
            self.store["shadow_95_samples"] += 1
        except Exception as exc:
            # Analysis must be invisible to the control path if an unexpected
            # forecast/input shape occurs.
            self.store["shadow_skip_reason"] = f"sample raised {exc!r}"
            self.logger.debug(f"[Shadow] pacing sample skipped: {exc!r}")

    def _publish_flood_preview(self, snapshot, decision):
        """Write sigen_flood_preview.json so openmeteo_battery_optimiser.py can report
        the flood-export gate verbatim instead of re-deriving it.  Best-effort and
        side-effect-free with respect to control — any failure is logged and swallowed
        so it can never disrupt the manager tick.  Published every tick (incl. daytime)
        because the preview is forward-looking: would_fire answers "would the gate drain
        tonight given the current forecast and SOC", which is exactly what the advisory's
        20:00 (still-daylight) run needs."""
        try:
            preview = self.manager.compute_flood_preview(snapshot)
        except Exception as exc:
            self.logger.debug(f"[FloodPreview] compute failed: {exc!r}")
            return
        try:
            today_export_kwh = float(
                self.latest_inverter_data.get("gridDailyExportKwh", 0.0) or 0.0
            )
        except (TypeError, ValueError):
            today_export_kwh = 0.0
        preview["today_export_kwh"] = round(today_export_kwh, 2)
        preview["export_active"]    = bool(getattr(snapshot, "export_active", False))
        preview["decision_action"]  = decision.action
        preview["generated_at"]     = datetime.now(timezone.utc).isoformat()
        preview["plugin_version"]   = self.pluginVersion
        path = ("/Library/Application Support/Perceptive Automation/"
                "Python Scripts/sigen_flood_preview.json")
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(preview, f, indent=2)
            os.replace(tmp, path)   # atomic — readers never see a half-written file
        except OSError as exc:
            self.logger.warning(f"[FloodPreview] Cannot write {path}: {exc}")

    def _build_manager_snapshot(self, soc_pct, export_enabled, vpp_reserved_kwh):
        """Construct the immutable snapshot passed to manager.evaluate().

        Writes nothing to the inverter or to disk. It is not free of effects:
        _event_cover keeps its own two entries in the store up to date and can
        log a [Cover] line the first time a cover changes.
        """
        _cover = self._event_cover(soc_pct)
        prefs = self.pluginPrefs

        # Auto-calibrated daily consumption — once the 48-slot profile has
        # enough real readings, its total daily kWh is a better estimate than
        # the static weekday/weekend prefs (which were originally hand-tuned).
        # Prefs still win when they're set to a non-default value, so the user
        # can override the auto-derived figure if they want.  Detection of
        # "user set a custom value" is approximate — any value differing from
        # the documented default by > 1 kWh is treated as user-intent.
        vpp_today_kwh, vpp_tomorrow_kwh = self._compute_vpp_export_by_date()

        profile      = self.store.get("consumption_profile", []) or []
        live_daily   = sum(profile) if len(profile) == 48 else 0.0
        # v5.104.0: `weekendKwh` is the FALLBACK for the two new per-day prefs, so
        # a user who had overridden the weekend keeps that override on both days
        # rather than silently reverting to auto-calibration on upgrade.
        _weekend_pref = _as_float(prefs.get("weekendKwh"), 30.0)
        weekday_pref  = _as_float(prefs.get("weekdayKwh"),  22.0)
        # v5.105.0: Monday falls back to the Tue-Fri pref, so a user who had
        # overridden the weekday figure keeps that override on Monday too.
        monday_pref   = _as_float(prefs.get("mondayKwh"),   weekday_pref)
        saturday_pref = _as_float(prefs.get("saturdayKwh"), _weekend_pref)
        sunday_pref   = _as_float(prefs.get("sundayKwh"),   _weekend_pref)
        if live_daily >= 5.0:    # plausibility floor — ignore wildly low partial profiles
            weekday_user_override  = abs(weekday_pref  - 22.0) > 1.0
            monday_user_override   = abs(monday_pref   - 22.0) > 1.0
            saturday_user_override = abs(saturday_pref - 30.0) > 1.0
            sunday_user_override   = abs(sunday_pref   - 30.0) > 1.0
            # v5.90.0: the uplift is MEASURED (was a hard-coded 1.30 — 1.30 charged
            # ~28 kWh against every Saturday when the measured mean was 23.4).
            # v5.104.0 / v5.105.0: measured PER DAY TYPE against a Tue-Fri base.
            # The profile sum is a blend over all days, so the four figures are
            # scaled to put the WEEK back where the profile says it is — see
            # _need_scales(). v5.78.0's rule stands: no uplift while the house is
            # empty, because an uplift models people at home on a Saturday and
            # there are none.
            if self.store.get("away_active"):
                mon_uplift = sat_uplift = sun_uplift = 1.0
            else:
                mon_uplift, sat_uplift, sun_uplift = self._measured_day_uplifts()
            wd_scale, mon_scale, sat_scale, sun_scale = _need_scales(
                mon_uplift, sat_uplift, sun_uplift)
            if not weekday_user_override:
                weekday_pref  = round(live_daily * wd_scale,  1)
            if not monday_user_override:
                monday_pref   = round(live_daily * mon_scale, 1)
            if not saturday_user_override:
                saturday_pref = round(live_daily * sat_scale, 1)
            if not sunday_user_override:
                sunday_pref   = round(live_daily * sun_scale, 1)

        # Octopus Saving Session — a JOINED window live right now, from the cache the
        # hourly poll leaves behind (never a network call on the manager cycle).
        _ss_window = self._saving_session_window()
        _hh_window = self._happy_hour_window()
        _hh_next_start, _hh_next_kwh = self._next_happy_hour_today()
        # review 06-12-2026: is there a forecast, and which day is it for? The
        # weekly mean is read only when the answer is no, or when the forecast is
        # still yesterday's (the first half hour after midnight).
        _fc_date, _fc_valid = self._forecast_validity()
        _recent_pv = (None if (_fc_valid and _fc_date == _local_today_str())
                      else self._recent_pv_mean_kwh())
        _arrays_ok, _arrays_total = self._partial_forecast_arrays()

        return ManagerSnapshot(
            current_soc_pct    = soc_pct,
            capacity_kwh       = _as_float(prefs.get("batteryCapacityKwh"), 35.04),
            saving_session_active = _ss_window is not None,
            saving_session_hours  = float((_ss_window or {}).get("hours", 1.0)),
            saving_session_points_kwh = float((_ss_window or {}).get("points", 0) or 0),
            happy_hour_active     = _hh_window is not None,
            happy_hour_hours      = float((_hh_window or {}).get("hours", 1.0)),
            happy_hour_next_start = _hh_next_start,
            happy_hour_next_kwh   = _hh_next_kwh,
            efficiency        = _as_float(prefs.get("batteryEfficiency"), 94) / 100.0,
            dawn_target_pct    = self._dawn_target_pct(),                      # v4.0: retained for VPP/storm
            health_cutoff_pct  = _as_float(prefs.get("batteryHealthCutoff"), 1),
            # v5.114.0: the floor the house really stops at while the grid is up
            # (the Flux backup reserve once armed), the wear figure the Flux
            # planner prices with, and whether an import is running or queued.
            reserve_floor_pct  = self._policy_discharge_floor_pct(),
            wear_p_per_kwh     = self._wear_p_per_kwh(),
            import_pending     = bool(self.store.get("import_active")
                                      or self.store.get("import_scheduled_time") is not None),
            flux_owns_cheap_window = self._flux_owns_cheap_window(),
            # 5.130.0: the agreed overnight minimum, from the same function Flux uses.
            cheap_window_min_pct   = self._cheap_window_minimum_pct(),
            # 5.124.0: an Axle event the battery cannot cover alone.
            event_cover_active     = bool(_cover is not None and _cover.active),
            event_cover_target_pct = float(_cover.target_pct) if _cover else 0.0,
            event_cover_reason     = _cover.reason if _cover else "",
            export_enabled     = export_enabled,
            max_export_kw      = _max_export_kw(self),
            inverter_max_kw    = _as_float(prefs.get("inverterMaxKw"), 10.0),
            export_rate_p      = self._export_rate_live_p(),
            weekday_kwh        = weekday_pref,
            monday_kwh         = monday_pref,
            saturday_kwh       = saturday_pref,
            sunday_kwh         = sunday_pref,
            pv_watts                = int(self.latest_inverter_data.get("pvPowerWatts", 0)),
            house_load_watts        = int(self.latest_inverter_data.get("homePowerWatts", 0)),
            export_active           = self.store["export_active"],
            corrected_today_kwh     = float(self.latest_forecast_data.get("correctedTodayKwh", 0.0)),
            corrected_tomorrow_kwh  = float(self.latest_forecast_data.get("correctedTomorrowKwh", 0.0)),
            tariff                  = self._build_tariff_data(),
            forecast_p50            = self.latest_forecast_data.get("_hourly_p50_today", {}),
            dawn_times              = self.latest_forecast_data.get("_dawn_times", {}),
            forecast_date           = _fc_date,
            forecast_valid          = _fc_valid,
            recent_pv_mean_kwh      = _recent_pv,
            forecast_arrays_ok      = _arrays_ok,
            forecast_arrays_total   = _arrays_total,
            consumption_profile     = self.store.get("consumption_profile", []),
            day_profiles            = self._day_profiles(
                {0: monday_pref, 1: weekday_pref, 2: weekday_pref, 3: weekday_pref,
                 4: weekday_pref, 5: saturday_pref, 6: sunday_pref}),
            now                     = datetime.now(timezone.utc),
            bias_factor                 = float(self.latest_forecast_data.get("biasFactor", 1.0)),
            # v5.65.0: the control path's own factor. Falls back to biasFactor and
            # then 1.0, so a forecast payload predating the bands still behaves as
            # it did rather than silently dropping the correction altogether.
            bias_factor_today           = float(
                self.latest_forecast_data.get("biasFactorToday")
                or self.latest_forecast_data.get("biasFactor", 1.0) or 1.0),
            vpp_active                  = (self.store["vpp_active"]
                                           and not self._vpp_flux_carries()),
            vpp_reserved_kwh            = vpp_reserved_kwh,
            vpp_today_kwh               = vpp_today_kwh,
            vpp_tomorrow_kwh            = vpp_tomorrow_kwh,
            solar_overflow_active       = self.store["solar_overflow_active"],
            solar_overflow_charge_cap   = self.store["solar_overflow_charge_cap_w"],
            solar_overflow_released_at  = self.store.get("solar_overflow_released_at"),
            solar_overflow_target_pct   = _as_float(prefs.get("solarOverflowTargetSoc"),
                                                    SOLAR_OVERFLOW_TARGET_SOC_PCT),
            solar_overflow_min_end_pct  = _as_float(prefs.get("solarOverflowMinEndSoc"),
                                                    SOLAR_OVERFLOW_MIN_END_SOC_PCT),
            # RAW todayKwh, never correctedTodayKwh: the 40 kWh threshold is
            # calibrated against the raw model total, and the bias band factor
            # reaches ~1.2 around 30 kWh, so feeding the corrected figure to a
            # raw-calibrated gate would move it by a fifth without anyone noticing.
            # 5.153.0: the OPEN-SKY raw figure. With the shade grid todayKwh is
            # the shaded raw total, about a tenth lower from spring to autumn,
            # and the threshold was measured on open-sky kWh.
            raw_today_kwh               = open_sky_today_kwh(self.latest_forecast_data),
            bank_first_small_latched    = bool(
                self.store.get("bank_first_small_latched", False)),
            solar_overflow_bank_first_max_kwh = _as_float(
                prefs.get("solarOverflowBankFirstMaxKwh"),
                SOLAR_OVERFLOW_BANK_FIRST_MAX_KWH),
            solar_overflow_bank_first_soc     = _as_float(
                prefs.get("solarOverflowBankFirstSoc"),
                SOLAR_OVERFLOW_BANK_FIRST_SOC_PCT),
            # storm_active is set by _apply_storm_override AFTER the snapshot is built
            # (it already mutates dawn_target_pct/export_enabled there) — see step 4.
            flood_prev_target_soc       = float(self.store.get("flood_prev_target_soc") or 0.0),
            # v5.90.0 — what has actually happened today (Stage 3). home_today_kwh is
            # None until the daily-energy object has seen a reading today, so a
            # fresh start cannot present 0.0 kWh used as a measurement.
            pv_tracking_factor          = float(self.store.get("pv_track_factor", 1.0) or 1.0),
            pv_tracking_ratio           = self.store.get("pv_track_ratio"),
            home_today_kwh              = self._home_today_measured_kwh(),
            home_today_partial          = bool(self.store.get("energy_day_partial", False)),
        )

    def _apply_seasonal_override(self, snapshot):
        """Raise resilience floor in winter months (Oct–Mar) — longer nights."""
        local_month = _london_now().month

        applied = None
        if local_month in (10, 11, 12, 1, 2, 3):
            winter_buf = _as_float(self.pluginPrefs.get("winterBufferPct"), 20)
            if winter_buf > snapshot.dawn_target_pct:
                snapshot.dawn_target_pct = winter_buf
                applied = winter_buf
        # Log only on a state change — this runs every 60s evaluate, so an
        # unconditional log spammed the event log all winter.
        if applied != self.store.get("seasonal_override_applied"):
            if applied is not None:
                log(f"[Seasonal] Winter buffer active (month {local_month}): "
                    f"resilience floor raised to {applied:.0f}%")
            elif self.store.get("seasonal_override_applied") is not None:
                log("[Seasonal] Winter buffer no longer active - back to summer floor")
            self.store["seasonal_override_applied"] = applied

    def _log_bank_first(self, decision, snapshot, soc_pct):
        """One line when the hold starts, one when it lifts. At most two a day.

        Without the second line, "banking correctly" and "the gate is stuck" look
        exactly the same in the log.
        """
        try:
            store     = self.store
            local_now = _to_london(snapshot.now)
            today_str = local_now.strftime("%Y-%m-%d")
            if store.get("bank_first_logged_date") != today_str:
                store["bank_first_logged_date"]    = ""
                store["bank_first_release_logged"] = False

            # One read, two lines. v5.111.1 moved both the opening and the closing
            # line onto the three-state field so they cannot disagree about what the
            # gate did; `holding` is now derived rather than read separately.
            state   = getattr(decision, "bank_first_state", BANK_FIRST_NOT_ASKED)
            holding = (state == BANK_FIRST_HOLDING)
            gate    = float(getattr(decision, "bank_first_gate_pct", 0.0) or 0.0)
            gate    = min(SOLAR_OVERFLOW_BANK_FIRST_SOC_MAX, max(0.0, gate))

            if holding and store.get("bank_first_logged_date") != today_str:
                store["bank_first_logged_date"] = today_str
                max_kwh = min(float(snapshot.solar_overflow_bank_first_max_kwh or 0.0),
                              SOLAR_OVERFLOW_BANK_FIRST_KWH_MAX)
                # v5.111.3: quote the forecast the day was CLASSIFIED on, not the
                # one showing now — see the setter in _record_bank_first_metrics. A
                # missing figure prints no figure: an absent number is a worse read
                # than no number only when the reader cannot tell which they have.
                latched_kwh   = store.get("bank_first_latched_small_kwh")
                latched_local = str(store.get("bank_first_latched_small_local") or "")
                if latched_kwh is None:
                    fc_clause = "today's forecast is below the"
                else:
                    fc_clause = (f"today's forecast was {float(latched_kwh):.1f} kWh when "
                                 f"the day was classified small"
                                 f"{f' at {latched_local}' if latched_local else ''}, "
                                 f"below the")
                log(f"[Manager] Banking first - daytime export held until SOC reaches "
                    f"{gate:.0f}%. SOC {soc_pct:.1f}%, {fc_clause} "
                    f"{max_kwh:.1f} kWh cap-saturation threshold, so nothing is gained "
                    f"by selling early - the surplus is still there this afternoon.")

            # v5.111.1: `not holding` is not evidence of a release — see the
            # BANK_FIRST_* constants in battery_manager.py for the 19-09-2026 line
            # that claimed the hold was satisfied at 36% SOC because the physics gate
            # had refused one tick after the hold engaged. Read the state instead, so
            # this fires once, on a gate that genuinely ran and let the day through.
            if (state == BANK_FIRST_RELEASED
                    and store.get("bank_first_logged_date") == today_str
                    and not store.get("bank_first_release_logged")
                    and int(store.get("bank_first_blocked_samples", 0)) > 0):
                store["bank_first_release_logged"] = True
                held_min  = int(store.get("bank_first_blocked_samples", 0))
                withheld  = float(store.get("bank_first_withheld_kwh", 0.0))
                peak_kw   = float(store.get("bank_first_peak_surplus_kw", 0.0))
                log(f"[Manager] Bank-first satisfied at {local_now.strftime('%H:%M')} - "
                    f"SOC {soc_pct:.1f}%, export handed back to the overflow gate. "
                    f"Held {held_min // 60}h{held_min % 60:02d}m, {withheld:.1f} kWh not "
                    f"exported, peak surplus {peak_kw:.1f} kW "
                    f"(cap {float(snapshot.max_export_kw or 0.0):.1f} kW).")
        except Exception as exc:
            self.logger.debug(f"[BankFirst] log skipped: {exc!r}")

    def _log_manager_decision(self, decision, snapshot, soc_pct):
        """Log manager decisions only on action change — no periodic heartbeat."""
        last_action    = self.store.get("last_manager_action", "")
        action_changed = decision.action != last_action

        # Bank-first gets its own matched pair, ABOVE the action-change gate. It has
        # to: the action does not change when the hold bites — the manager was
        # already sitting on self_consumption overnight — so every path below returns
        # early and the hold would be completely silent. An absence always reads as a
        # fault, and a page that withholds something must say so.
        self._log_bank_first(decision, snapshot, soc_pct)

        if decision.action == ACTION_SOLAR_OVERFLOW:
            if not action_changed:
                return
            log(
                f"[Manager] SOC={soc_pct:.1f}%  PV={snapshot.pv_watts}W  "
                f"Action=solar_overflow"
            )
            if self.debug:
                for line in decision.reason.split("\n"):
                    indigo.server.log(f"  {line}")
        else:
            if not action_changed:
                return
            log(
                f"[Manager] SOC={soc_pct:.1f}%  PV={snapshot.pv_watts}W  "
                f"Action={decision.action}  {decision.reason}"
            )

        # v5.22.0 — Decision audit trail (plan-object pattern from
        # battery_manager.py v3.5).  Logged on action change so the WHY of the
        # new action is visible without re-running with debug on.  Silently
        # skipped when audit_trail is empty (e.g. unit-test Decisions
        # constructed directly without going through evaluate()).
        # 5.147.4: debug only. Eleven lines at every change of action and
        # every start, and the one-line reason above already says why
        # (CliveS, 25-Nov-2026).
        audit_trail = getattr(decision, "audit_trail", None) or []
        if audit_trail and getattr(self, "debug", False):
            log("[Manager] === DECISION AUDIT ===")
            tag_width = max((len(t) for t, _ in audit_trail), default=10)
            for tag, msg in audit_trail:
                log(f"[Manager]   [{tag:<{tag_width}}]  {msg}")
            log("[Manager] ======================")

        self.store["last_manager_action"] = decision.action

    def _dawn_target_pct(self):
        """The summer resilience floor, as a percent.

        One reader for one rule. Four call sites used to coerce this pref
        independently, every one of them falling back to 10 — a value the plugin
        itself refuses: `validatePrefsConfigUi` rejects anything under 15 at save
        time, and the startup migration raises a stored value below 15. So the
        only state that could ever have produced a 10 was a pref that had never
        been written, and 10 is exactly the health floor this buffer exists to
        sit above.

        The migration's own read is deliberately NOT routed through here — it has
        to see the raw pre-migration value to know whether to raise it.
        """
        value = _as_float(self.pluginPrefs.get("dawnSocTarget"), 15)
        # Review 06-12-2026: a value saved before the dialog refused it. "nan"
        # and "inf" are numbers to float(), and a comparison with NaN is always
        # False, so neither may reach the planner; 150 is held at 100.
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            return 15.0
        return min(100.0, max(15.0, float(value)))

    def _solar_refill_outlook(self, soc_pct):
        """Will today's solar refill the lockout reserve on its own? Answer it NOW.

        Returns {releases, surplus_kwh, needed_kwh, is_daytime} or None when the
        question cannot be answered (no SOC, no forecast yet, anything raising).
        None is a real answer here — the caller then falls back to naming both
        rules without claiming to know which will apply.

        Built the SAME way _evaluate_manager_impl builds it inside a lockout
        window — provisional snapshot, then the manager's own 24h balance — so
        the alert and the decision cannot disagree. Neither call touches the
        inverter or the disk (the build only keeps the event-cover entries in
        the store up to date), and neither holds a lock of its own; _state_lock
        is an RLock, so re-entering is safe.

        The two figures are worth returning even when the answer is no: they are
        what makes "not yet" checkable rather than a bare refusal, and they are
        the numbers that were missing from the log on 26-Jul-2026 when export sat
        suppressed for 20 minutes with no way to see what the plugin was judging.
        """
        if soc_pct is None:
            return None
        try:
            provisional = self._build_manager_snapshot(
                soc_pct, bool(self.pluginPrefs.get("exportEnabled", False)), 0.0,
            )
            balance = self.manager._calculate_24h_balance(provisional)
        except Exception as exc:
            log(f"[PowerCut] Could not work out the solar-refill outlook ({exc!r})",
                level="WARNING")
            return None

        cap_kwh     = _as_float(self.pluginPrefs.get("batteryCapacityKwh"), BATTERY_CAPACITY_KWH)
        floor_kwh   = self._power_cut_lockout_soc_floor() / 100.0 * cap_kwh
        battery_kwh = float(getattr(balance, "battery_kwh", 0.0))
        is_daytime  = bool(getattr(balance, "is_daytime", False))
        surplus     = max(0.0, float(getattr(balance, "remaining_solar_kwh", 0.0))
                          - float(getattr(balance, "remaining_home_to_dusk_kwh", 0.0)))
        # Quote the margin-inflated figure, because that is the bar actually used.
        needed      = max(0.0, floor_kwh - battery_kwh) * POWER_CUT_LOCKOUT_REFILL_MARGIN

        return {
            "releases": _solar_refill_releases_lockout(
                is_daytime          = is_daytime,
                soc_pct             = soc_pct,
                min_soc_pct         = self._power_cut_lockout_min_soc(),
                battery_kwh         = battery_kwh,
                floor_kwh           = floor_kwh,
                remaining_solar_kwh = float(getattr(balance, "remaining_solar_kwh", 0.0)),
                home_to_dusk_kwh    = float(getattr(balance, "remaining_home_to_dusk_kwh", 0.0)),
            ),
            "surplus_kwh": surplus,
            "needed_kwh":  needed,
            "is_daytime":  is_daytime,
        }

    def _act_on_decision(self, decision):
        """Translate a Decision into Modbus writes."""
        if not self.modbus:
            return

        action      = decision.action
        # 5.141.0: an import whose cheap window has closed stops before anything
        # else is decided, so the decision below starts from a clean slate.
        self._end_import_past_its_window()
        prev_import = self.store["import_active"]
        prev_export = self.store["export_active"]

        # v5.114.0: a grid charge this process did not start is one left running
        # across a restart, and the restart has wiped the fact that it was bought
        # at the day rate. Record it so Flux still holds back the peak export.
        # (Never reached while Flux holds the inverter, so its own cheap-window
        # charge is not mistaken for one; _note_day_rate_import ignores the cheap
        # window regardless. VPP pre-charge and a free Happy Hour own their charge.)
        # Review 02-10-2026: read the REMOTE mode register (40031, as the verify
        # pass saw it this minute). This compared emsWorkMode, which is 30003 and
        # never says "Charge Grid First", so the check had never fired.
        _seen = self.store.get("remote_ems_mode_seen") or (None, 0.0)
        if (not prev_import
                and _seen[0] in _IMPORT_EMS_MODES and time.time() - _seen[1] < 120.0
                and not self.store.get("happy_hour_import_active")
                and self.store.get("vpp_state", VPP_IDLE) == VPP_IDLE
                and not self._cold_warmup_recent()):      # 5.147.0: ours, and tiny
            self._note_day_rate_import()

        # ── Retract a stale scheduled import (v5.65.0) ──────────────────────
        # ACTION_SCHEDULE_IMPORT armed a stored time that NOTHING ever cleared
        # except the firing itself. The manager re-emits SCHEDULE_IMPORT on every
        # tick while it still wants the import, so any other action means it has
        # changed its mind — but the stored time survived, fired regardless with
        # no fresh import_needed check, and the anti-oscillation guard in the
        # SELF_CONSUMPTION branch then HELD the unwanted import until the stored
        # target SOC was reached. On Tracker the midnight-deferral path can arm
        # this ~8 hours ahead, which is a long time for the forecast to improve.
        # Cost when it fires: 10 kW of grid import nobody wanted, against the
        # self-sufficiency KPI, with one INFO line to show for it.
        #
        # Deliberately does NOT retract while an import is actually running —
        # that is the STOP_IMPORT branch's job, and clearing here would strand
        # the in-flight import's bookkeeping.
        if (action != ACTION_SCHEDULE_IMPORT
                and not prev_import
                and self.store.get("import_scheduled_time") is not None):
            log(f"[Manager] Scheduled import retracted - manager now wants "
                f"'{action}' instead of the import it had queued for "
                f"{_local_time(self.store['import_scheduled_time'])}")
            self.store["import_scheduled_time"]   = None
            self.store["import_scheduled_logged"] = False

        cheap_purpose = (getattr(decision, "import_purpose", None) == CHEAP_WINDOW_PURPOSE)
        if (self.store.get("cheap_window_import_active")
                and not (action == ACTION_START_IMPORT and cheap_purpose)):
            # 5.130.0: the cheap-window charge runs to the END of the window and no
            # further. Any other decision — 05:00 passing, Flux taking the window
            # back, a VPP window — hands back here, whatever the battery reached,
            # so it can never go on charging at the day rate.
            self._end_cheap_window_import(
                "the cheap window has closed" if not self._in_flux_cheap_window()
                else f"the manager now wants '{action}'")
            prev_import = False

        if action == ACTION_START_IMPORT and cheap_purpose:
            self._drive_cheap_window_import(decision, prev_import)

        elif action == ACTION_START_IMPORT:
            if not prev_import:
                log(f"[Manager] Starting grid import: {decision.reason}")
                power_w = min(decision.power_watts or 10000,
                              int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000))
                # Hardware backstop: charge cutoff a little above the software
                # target so a plugin crash / Modbus outage mid-import cannot
                # grid-charge unbounded toward 100% (the export path has the
                # symmetric set_discharge_cutoff floor). +3% headroom keeps the
                # software SOC compare as the primary stop.
                cutoff = min((decision.target_soc_pct or 100.0) + 3.0, 100.0)
                if self._force_charge(power_w, cutoff):
                    self.store["import_active"]     = True
                    self.store["import_target_soc"] = decision.target_soc_pct
                    self.store["import_until"]      = self._import_window_end_utc(
                        datetime.now(timezone.utc))
                    self.store["export_active"]     = False
                    _note_export_stopped(self, prev_export)   # an import took over
                    self.store["had_import_today"]  = True   # daily history flag
                    self._note_day_rate_import()
                    self._set_import_cutoff(cutoff)
                    # 5.117.0: only the power-cut reserve is an emergency. This
                    # fired for every charge, so a trigger on it ran for every
                    # cheap-window and peak top-up buy as well.
                    if _is_reserve_import(getattr(decision, "import_purpose", None)):
                        self._trigger_event("emergencyImportTriggered")

        # There is deliberately NO ACTION_STOP_IMPORT branch. battery_manager has not
        # returned that action since the v4.0 sufficiency model, and the import
        # teardown lives in the SELF_CONSUMPTION branch below (target reached) and
        # the unconditional target check at the end of this method. A dead copy sat
        # here until v5.100.0 and read as the place imports were ended (10-09-2026
        # review: "the teardown sits in a branch nothing can reach").

        elif action == ACTION_SCHEDULE_IMPORT:
            # v5.100.0: never arm while an import is RUNNING. The planner's window
            # used to exclude the slot in progress, so mid-import it re-emitted
            # SCHEDULE for the NEXT half-hour; stored, that time outlived the import
            # (nothing clears it on completion) and _check_scheduled_import fired a
            # second charge seconds after the first reached target. The running
            # import is the plan; the manager re-plans the moment it ends.
            if not prev_import:
                # Store the scheduled time - checked in _check_scheduled_import
                self.store["import_scheduled_time"] = decision.scheduled_time
                self.store["import_target_soc"]     = decision.target_soc_pct
                # Read back when the schedule fires, for the event only.
                self.store["import_scheduled_purpose"] = str(
                    getattr(decision, "import_purpose", "") or "")
                if self.store.get("import_scheduled_logged") != str(decision.scheduled_time):
                    log(f"[Manager] Import scheduled: {decision.reason}")
                    self.store["import_scheduled_logged"] = str(decision.scheduled_time)

        elif action == ACTION_START_EXPORT:
            # Idempotent: only call night_export if not already exporting
            if not prev_import and not prev_export:
                log(f"[Manager] Starting night export: {decision.reason}")
                inv_max_w = int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000)
                # 5.142.0: the discharge limit is the inverter maximum, as
                # night_export's docstring says: the inverter's commissioned DNO
                # cap limits the grid export. Flood prevention used to pass its DNO
                # cap here (decision.power_watts), so the house load came out of
                # the 4 kW and _verify_ems_registers, which expects inverter max
                # whenever export_active is set, "corrected" it with a WARNING a
                # minute later on every flood export.
                started = bool(self.modbus.night_export(inv_max_w))
                if started and decision.target_soc_pct > 0:
                    # Set hardware floor so battery stops automatically at target SOC.
                    # Plugin resets this cutoff on return to self-consumption.
                    # Never below the policy floor. Flood prevention drains the
                    # battery to make room for tomorrow's sun, which is worth
                    # money; the reserve is there for a power cut, which is
                    # not about money. Read the floor BEFORE recording the
                    # flood target, or the target would be compared with
                    # itself.
                    floor  = self._policy_discharge_floor_pct()
                    target = max(float(decision.target_soc_pct), floor)
                    # 5.142.0: CHECKED. An unchecked failure here recorded the
                    # target anyway, the verify pass then left 40048 alone for the
                    # whole drain, and nothing stopped the battery at the target.
                    # No floor, no drain: hand back and let the next cycle retry.
                    if self.modbus.set_discharge_cutoff(target):
                        self._set_flood_prev_target(target)
                        log(f"[Manager] Discharge cutoff set to {target:.0f}% "
                            f"(flood prevention floor)")
                        self._trigger_event("floodPreventionStarted")
                    else:
                        log(f"[Manager] Flood prevention floor ({target:.0f}%) could not "
                            f"be set - export stopped, retrying next cycle", level="WARNING")
                        if not self.modbus.set_self_consumption():
                            self.store["vpp_handback_pending"] = True
                        started = False
                if started:
                    self.store["export_active"]      = True
                    self.store["export_count_today"] = (
                        self.store.get("export_count_today", 0) + 1
                    )
                    self._trigger_event("exportStarted")

        elif action == ACTION_VPP_EXPORT:
            # VPP event window: self-drive the export, re-evaluated each tick by
            # _drive_vpp_export() which picks bank-surplus (mode 0x02 + charge cap,
            # daytime with ample PV) or discharge (0x05/0x06) from live PV vs the
            # export target. The discharge floor was set at pre-charge (next-day
            # reserve) — leave it. Axle settle on the meter so this counts
            # identically; their own dispatch is ignored.
            if not prev_export:
                log(f"[Manager] VPP export - {decision.reason}")
            # A Saving Session that ENDS under a VPP window hands the export over
            # to it (v5.112.5). Only a SELF_CONSUMPTION decision used to clear the
            # session flag, and the manager decides VPP_EXPORT for as long as the
            # VPP window runs, so the flag outlived the session (21-Sep-2026: a
            # 19:00 end cleared at 19:33) and _driven_export_owns_registers() kept
            # vouching for an owner that had gone. No write here: the VPP window is
            # still driving, and its own end hands back and clears export_active.
            # While the session window is still live the flag stays, because the
            # session owns its own tail once the VPP window ends.
            if (self.store.get("saving_session_export_active")
                    and not self._saving_session_window()):
                self.store["saving_session_export_active"] = False
                log("[Manager] Saving Session ended during an Axle VPP window - "
                    "the VPP window carries the export and hands back when it ends")
            self._drive_vpp_export()

        elif action == ACTION_SAVING_SESSION:
            # Octopus Saving Session: drive the export exactly the way a VPP window
            # is driven — same proven path, same live PV vs export-target choice
            # between banking surplus and discharging. The manager re-decides every
            # cycle, so if the dawn projection turns against us mid-window the very
            # next decision drops out of this branch and the export stands down.
            if not self.store.get("saving_session_export_active"):
                log(f"[Manager] Saving Session export - {decision.reason}")
                self.store["saving_session_export_active"] = True
                # Claim the driver's sub-mode state, exactly as _vpp_transition does
                # on entry to VPP_ACTIVE. Without this a session inherits whatever
                # sub-mode the LAST driven window left behind, and _drive_vpp_export
                # only writes the mode register on a sub-mode CHANGE — so a session
                # following another session (both "discharge") would write NOTHING
                # and "export" in whichever mode the previous hand-back left, which
                # is 0x02 self-consumption. No export, no error, no log line.
                # A VPP window is unaffected either way: _end_vpp_export and
                # _vpp_transition(VPP_ACTIVE) both already reset these.
                self.store["vpp_export_submode"]    = None
                self.store["vpp_bank_charge_cap_w"] = -1
            self._drive_vpp_export()

        elif action == ACTION_HAPPY_HOUR_IMPORT:
            # FREE electricity for a booked hour: grid-charge at inverter max.
            # Reuses force_charge (mode 0x03 + charge limit + the hardware charge
            # cutoff) — the same proven path ACTION_START_IMPORT drives, so a
            # crash mid-window cannot leave it charging unbounded.
            #
            # v5.112.0: the hardware cutoff IS the stop now, set at the target
            # itself rather than three points above it. The manager used to stop
            # the import in software on reaching the target and hand back to self
            # consumption, which put the house on the battery for the rest of the
            # free hour. It now stays in the import to the end of the window, so
            # the cutoff is what ends the charging, and the battery's discharge is
            # pinned at zero so the house runs on the grid, which is free.
            target = float(decision.target_soc_pct or 95.0)
            cutoff = min(target, 100.0)
            self._note_happy_hour_span(self._happy_hour_window())
            if not self.store.get("happy_hour_import_active"):
                power_w = min(int(decision.power_watts or 10000),
                              int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000))
                if self.modbus and self.modbus.connected and \
                        self._force_charge(power_w, cutoff):
                    # Anchor the free-kWh measurement on the cumulative import
                    # counter, captured ONCE at entry. A delta from one anchor is
                    # the only way a restart mid-window cannot double-count.
                    self.store["happy_hour_import_active"] = True
                    # None when the import figure has had no reading today: the
                    # free kWh are then reported as not known, never measured
                    # from a place-holder 0 (batch H, point 9).
                    self.store["happy_hour_anchor_kwh"] = self._day_kwh(
                        "grid_import_daily_kwh")
                    # 5.136.0: and the battery's own charge counter, so the result
                    # can say how much of the free power was stored rather than
                    # assume it. None when the inverter has not given a reading.
                    self.store["happy_hour_battery_anchor_kwh"] = _as_float(
                        (self.latest_inverter_data or {}).get("batteryDailyChargeKwh"), None)
                    self.store["import_active"] = True
                    self.store["import_target_soc"] = target
                    self._set_import_cutoff(cutoff)
                    # Best effort: _verify_ems_registers expects zero for as long
                    # as the free import runs and re-asserts it within a minute.
                    self.modbus.set_discharge_limit(0)
                    self._save_accumulators()   # persist the anchor immediately
                    log(f"[Manager] Happy Hour import - {decision.reason}")
                else:
                    log("[Manager] Happy Hour import could not be started "
                        "(inverter unreachable or the charge command was refused)",
                        level="WARNING")
            elif abs(target - float(self.store.get("import_target_soc") or 0.0)) >= 1.0:
                # The target moves mid-window when the afternoon passes the clip
                # test (95 -> 100). Move the hardware stop with it, or the battery
                # stops at the old figure while the plan says the new one.
                if self.modbus and self.modbus.connected and \
                        self.modbus.set_charge_cutoff(cutoff):
                    self.store["import_target_soc"] = target
                    self._set_import_cutoff(cutoff)
                    log(f"[Manager] Happy Hour import - target now {target:.0f}%")

        elif action == ACTION_STOP_EXPORT:
            if prev_export:
                log("[Manager] Stopping night export - returning to self-consumption")
                self._hand_back_confirmed("the night export stop")
                # Clean up flood prevention cutoff if it was active
                flood_target = self.store.get("flood_prev_target_soc")
                if flood_target:
                    self._set_flood_prev_target(None)
                    # The policy floor, NOT the bare health floor: while the Flux
                    # strategy is armed it owns a reserve that must survive an
                    # export ending. _set_flood_prev_target first, so the floor is
                    # computed without the target being cleared.
                    floor = self._write_policy_floors()
                    log(f"[Manager] Discharge cutoff reset to {floor:.0f}% (policy floor)")
                    self._trigger_event("floodPreventionStopped")
                self.store["export_active"] = False
                self._trigger_event("exportStopped")

        elif action == ACTION_SOLAR_OVERFLOW:
            # Daytime charge cap: stay in mode 0x02, reduce HOLD_ESS_MAX_CHARGE.
            # PV keeps generating at full power; surplus flows to grid.
            cap_w     = decision.power_watts
            export_kw = decision.export_kw
            prev_cap  = self.store["solar_overflow_charge_cap_w"]

            if not self.store["solar_overflow_active"]:
                # First entry: ensure self-consumption mode, then apply cap.
                # set_self_consumption() resets charge limit to inv_max_w so we
                # must call set_charge_limit() immediately after.
                log(
                    f"[Manager] Solar overflow starting: target export {export_kw:.2f} kW, "
                    f"charge cap {cap_w}W"
                )
                indigo.server.log("  PV surplus flowing to grid")
                self.modbus.set_self_consumption()
                # If flood prevention was running overnight and dawn broke before
                # the target SOC was reached, reset the discharge cutoff register
                # now so it does not act as a hidden floor during daytime operation.
                flood_target = self.store.get("flood_prev_target_soc")
                if flood_target:
                    self._set_flood_prev_target(None)
                    floor = self._write_policy_floors()
                    log(f"[Manager] Discharge cutoff reset to {floor:.0f}% "
                        f"(flood prevention interrupted at dawn)")
                    self._trigger_event("floodPreventionStopped")
                self.modbus.set_charge_limit(cap_w, quiet=True)
                if prev_import:
                    # v5.100.0: an import interrupted by dawn kept its raised charge
                    # cutoff (40047) — this path cleared the flag without restoring
                    # the register, and _verify_ems_registers then re-asserted the
                    # import target as the PV charge ceiling for the rest of the day.
                    self._restore_import_cutoff()
                self.store["solar_overflow_active"]       = True
                self.store["solar_overflow_charge_cap_w"] = cap_w
                self.store["export_active"]               = False
                self.store["import_active"]               = False
                _note_export_stopped(self, prev_export)   # dawn ended a night export
            elif abs(prev_cap - cap_w) > SOLAR_OVERFLOW_CAP_DEADBAND_W:
                # Cap has shifted by more than deadband — update inverter register silently.
                # No log here: Indigo shows all indigo.server.log() calls regardless of
                # level= so any per-cap-change line floods the event log. The 15-min
                # heartbeat summary already reflects the current cap in its reason string.
                self.modbus.set_charge_limit(cap_w, quiet=True)
                self.store["solar_overflow_charge_cap_w"] = cap_w
            # else: cap within deadband — idempotent, no Modbus writes

        elif action == ACTION_SELF_CONSUMPTION:
            # Saving Session stand-down. The window ending is only ONE of the ways to
            # get here — the manager also drops out of the branch mid-window if the
            # dawn projection turns against us, and that must stand the export down
            # just as promptly. Latch on the flag, not on the clock.
            if self.store.get("happy_hour_import_active"):
                self._end_happy_hour_import("the free hour ended")

            # One hand-back per tick (v5.112.4). _drive_vpp_export sets export_active
            # as well, so the generic export-end branch below used to run the whole
            # sequence a second time nine seconds later (live 10-Sep and 16-Sep-2026).
            session_handed_back = False
            if self.store.get("saving_session_export_active"):
                self.store["saving_session_export_active"] = False
                log("[Manager] Saving Session export ended - returning to self-consumption")
                if self.modbus and self.modbus.connected:
                    session_handed_back = True
                    if not self.modbus.set_self_consumption():
                        # Confirm, never assume: an unconfirmed hand-back is what left a
                        # VPP window exporting past its end (v5.64.0). Same lesson here.
                        log("[Manager] Saving Session hand-back to Self Consumption was "
                            "NOT confirmed - retrying on the next tick", level="WARNING")
                        self.store["vpp_handback_pending"] = True

            # A mode left stuck across a restart is corrected by _verify_ems_registers,
            # which reads the remote mode register (40031) every manager tick. The
            # check that used to sit here compared emsWorkMode (30003) with 40031's
            # names, could never be true, and was removed (review 02-10-2026).

            if prev_import:
                # Only cancel an active import if the target SOC has been reached.
                # Without this guard the manager oscillates: one tick of importing
                # nudges SOC above the viability floor → next evaluate() returns
                # SELF_CONSUMPTION → import cancelled → SOC drops → repeat.
                current_soc = self.latest_inverter_data.get("batterySoc", 0.0)
                target_soc  = self.store.get("import_target_soc", 0.0)
                if current_soc >= target_soc:
                    log(f"[Manager] Import complete ({current_soc:.1f}% >= {target_soc:.0f}%) - returning to self-consumption")
                    self._hand_back_confirmed("the import end")
                    self._restore_import_cutoff()
                    self.store["import_active"]     = False
                    self.store["import_target_soc"] = 0.0
                else:
                    # self.logger.debug respects Indigo's debug-logging toggle; the
                    # module log() helper passes a string level to indigo.server.log
                    # (which wants a logging int), so "DEBUG" there prints regardless.
                    self.logger.debug(
                        f"[Manager] Holding import - SOC {current_soc:.1f}% / "
                        f"target {target_soc:.0f}%")
            elif prev_export:
                # Flood prevention complete, export disabled, or other export end
                flood_target = self.store.get("flood_prev_target_soc")
                current_soc  = self.latest_inverter_data.get("batterySoc", 0.0)
                if flood_target:
                    log(f"[Manager] Flood prevention complete "
                        f"(SOC {current_soc:.1f}% reached {flood_target:.0f}% target) "
                        f"- returning to self-consumption")
                elif not session_handed_back:
                    log("[Manager] Export disabled - returning to self-consumption")
                # Still clear export_active below even when the session block has
                # already handed back: the retry for an unconfirmed hand-back
                # (vpp_handback_pending) refuses to run while it is True.
                if not session_handed_back:
                    self._hand_back_confirmed("the export end")
                if flood_target:
                    self._set_flood_prev_target(None)
                    floor = self._write_policy_floors()
                    log(f"[Manager] Discharge cutoff reset to {floor:.0f}% (policy floor)")
                    self._trigger_event("floodPreventionStopped")
                self.store["export_active"] = False
                # This is how most night exports end (the target was reached),
                # and it fired nothing (finding 87).
                _note_export_stopped(self, prev_export)
            elif self.store.get("solar_overflow_active"):
                # SOC dropped below release threshold — restore full charge rate
                log("[Manager] Solar overflow released - restoring full charge limit")
                self._hand_back_confirmed("the solar overflow release")   # resets charge limit to inv_max_w
                self.store["solar_overflow_active"]       = False
                self.store["solar_overflow_charge_cap_w"] = 0
                # Starts the manager's re-engage dwell (battery_manager v3.10).
                self.store["solar_overflow_released_at"]  = datetime.now(timezone.utc)

        # Check if active import has reached target SOC. NOT for a free Happy
        # Hour (v5.112.0): that import runs to the END of its window, with its
        # charging stopped by the hardware cutoff at the target, so the house
        # keeps drawing the free grid power instead of the battery. Ending it
        # here would hand back to self consumption with the free hour still
        # running, and the manager — seeing its import flag still set — would
        # never re-drive it. The window end and the overrun backstop end it.
        # 5.130.0: nor for the cheap-window charge, which HOLDS at its target to 05:00
        # (the hardware cutoff stops the charging) and is ended above, not here.
        if (self.store["import_active"] and not self.store.get("happy_hour_import_active")
                and not self.store.get("cheap_window_import_active")):
            current_soc = self.latest_inverter_data.get("batterySoc", 0.0)
            target_soc  = self.store["import_target_soc"]
            if current_soc >= target_soc:
                log(f"[Manager] Import target SOC {target_soc:.0f}% reached - stopping")
                self._hand_back_confirmed("the import end")
                self._restore_import_cutoff()
                self.store["import_active"]      = False
                self.store["import_target_soc"]  = 0.0

    def _set_flood_prev_target(self, target_soc_pct):
        """Set or clear flood-prevention target SOC, persisted to pluginPrefs.

        Persistence is critical: if the plugin restarts mid-pre-drain, the
        inverter's HOLD_ESS_DISCHARGE_CUTOFF register is still raised to the
        target. Without a persisted flag, startup() would lose the state and
        _verify_ems_registers() would reset the cutoff to the health floor —
        breaking the in-progress drain. Pass None or 0 to clear.
        """
        if target_soc_pct:
            self.store["flood_prev_target_soc"]    = target_soc_pct
            self.pluginPrefs["floodPrevTargetSoc"] = str(target_soc_pct)
        else:
            self.store["flood_prev_target_soc"]    = None
            self.pluginPrefs["floodPrevTargetSoc"] = ""
        # Crash-safe copy — runtime pluginPrefs writes only persist on a
        # graceful shutdown, and losing this flag mid-drain lets the verify
        # pass lower the raised hardware cutoff (see docstring).
        self._save_accumulators()

    def _event_cover(self, soc_pct):
        """The import an announced Axle event needs, or None (5.124.0).

        CliveS, 27-Sep-2026: the day buys nothing but free hours, and an Axle event
        the battery cannot cover — "an import to cover it so that the VPP runs
        fully and we have enough to get to 2am". flux_strategy.event_cover does
        the sums on the same half-hourly walk the Flux planner uses.

        Not inside 02:00-05:00 on Flux: the Flux charge already sizes itself for
        every event announced by then, and a manager import there would pre-empt
        it. Never raises; anything missing means no cover, and the house runs
        from the battery. The flag in the store is what makes Flux stand aside.
        """
        cover = None
        try:
            if (_flux_strategy is not None
                    and _as_bool(self.pluginPrefs.get("axleEnabled"), False)):
                tz  = _london_tz()
                now = datetime.now(timezone.utc)
                on_flux = str(((self.latest_rates_data or {}).get("tariff_info") or {})
                              .get("tariff_key") or "") == TARIFF_FLUX
                if not (on_flux and _flux_strategy.in_window(
                        now, tz, _flux_strategy.FLUX_CHEAP_START,
                        _flux_strategy.FLUX_CHEAP_END)):
                    inv = self.latest_inverter_data or {}
                    observed = {
                        "batterySoc":     float(soc_pct),
                        "pvPowerWatts":   float(inv.get("pvPowerWatts", 0) or 0),
                        "homePowerWatts": float(inv.get("homePowerWatts", 0) or 0),
                        "gridPowerWatts": float(inv.get("gridPowerWatts", 0) or 0),
                    }
                    inputs = self._flux_inputs(observed, time.time())
                    # 5.125.4: the cover reads today's sun with no lower limit.
                    cover_pv = self._flux_pv_forecast(cover=True)
                    if cover_pv is not None:
                        inputs = _replace(inputs, pv=cover_pv)
                    cover = _flux_strategy.event_cover(inputs, avoid_peak=on_flux)
        except Exception as exc:                            # noqa: BLE001
            self.logger.debug(f"[Cover] event cover not worked out: {exc!r}")
            cover = None
        active = bool(cover is not None and cover.active)
        key = ((cover.event_start.isoformat(), active) if cover is not None else None)
        if key != self.store.get("event_cover_key"):
            self.store["event_cover_key"] = key
            if cover is not None:
                log(f"[Cover] {'Buying now' if active else 'Planned'}: {cover.reason}"
                    + ("" if active else
                       f". It starts by {cover.start_by.astimezone(_london_tz()):%H:%M} "
                       f"if the battery is still short then"))
            elif self.store.get("event_cover_active"):
                log("[Cover] The Axle event no longer needs a grid top-up.")
        self.store["event_cover_active"] = active
        return cover

    def _set_manager_paused(self, paused, source):
        """Single entry point for pause/resume (Pause/Resume actions + the
        sigen_manager_paused variable).  Caller must hold self._state_lock.

        On PAUSE we hand the inverter back to self-consumption — the same safe
        baseline prepare_to_sleep() uses — so a latched force-charge or
        force-export cannot keep importing/exporting under a "Paused" label
        (the self-sufficiency KPI must never lose to a dead control).  The
        manager evaluate is then gated in _evaluate_manager while paused.
        On RESUME we force an immediate re-evaluation on the next tick.
        """
        was_paused = self.store.get("manager_paused", False)
        # Pause means hands off the inverter, and that has to include the Flux
        # supervisor — otherwise "Paused" would be a label on a plugin still
        # trading. Released BEFORE the hand-back write below, and before the
        # pause flag can be read by anything else.
        if paused and not was_paused:
            self._flux_preempt(f"the manager being paused ({source})")
        self.store["manager_paused"] = paused
        dev = self._find_device("batteryManager")
        if dev:
            dev.updateStateOnServer(
                "managerStatus", value="Paused" if paused else "Running"
            )
        # Mirror into the sigen_manager_paused variable — it is the ONLY thing
        # startup seeds the paused flag from, so an action-initiated pause that
        # never wrote it silently resumed inverter control after any restart
        # (and the variable disagreed with the device label throughout). The
        # variableUpdated value-compare guard makes this converge, not loop.
        try:
            _write_var(self, "sigen_manager_paused", self._sigenergy_folder_id(),
                            "true" if paused else "false")
        except Exception as exc:
            log(f"[Pause] Could not mirror pause state to variable: {exc}",
                level="WARNING")
        if paused:
            # Hand the inverter back to the safe baseline AND release any raised
            # discharge-cutoff floor (flood-prev / storm / VPP) + stand down any
            # in-flight VPP export — the same disengage prepare_to_sleep() uses.
            # Without the cutoff release a 'Paused' manager could leave the battery
            # locked above a raised SOC and silently force grid import for the whole
            # pause. import_active/export_active are cleared inside the helper.
            if self.modbus and self.modbus.connected:
                log(f"[Pause] Manager paused ({source}) - inverter returned to "
                    f"self-consumption and raised floors released; holding hands-off "
                    f"until resumed.")
            else:
                log(f"[Pause] Manager paused ({source}) - modbus offline, inverter "
                    f"left as-is; raised-floor flags cleared.")
            self._disengage_to_safe_baseline("Pause")
        elif was_paused:
            # Resume: re-evaluate now rather than waiting up to MANAGER_EVAL_INTERVAL.
            self.store["last_manager"] = 0.0
            # Resuming is the explicit end of the manual hold. The cooldown still
            # runs (see _flux_may_claim) — the person gets their hands back on the
            # inverter immediately, and Flux has to wait its turn.
            self._flux_clear_preempt()
            log(f"[Pause] Manager resumed ({source}) - re-evaluating immediately.")

    def _log_bank_first_setting(self, at_startup=False):
        """Say what the export hold is set to, on every prefs save.

        At start-up only the over-the-clamp warning is logged (5.147.6).

        A behaviour change that arrives silently on upgrade is not acceptable; an
        announced one is. It also puts the kill switch in the same line the owner
        reads when he wonders why nothing exported this morning.
        """
        try:
            max_kwh = _as_float(self.pluginPrefs.get("solarOverflowBankFirstMaxKwh"),
                                SOLAR_OVERFLOW_BANK_FIRST_MAX_KWH)
            if max_kwh <= 0.0:
                if not at_startup:
                    log("[Manager] Bank-first export hold: OFF (threshold 0) - daytime "
                        "export follows the forecast gate alone.")
                return
            gate = min(SOLAR_OVERFLOW_BANK_FIRST_SOC_MAX,
                       max(0.0, _as_float(self.pluginPrefs.get("solarOverflowBankFirstSoc"),
                                          SOLAR_OVERFLOW_BANK_FIRST_SOC_PCT)))
            clamped = min(max_kwh, SOLAR_OVERFLOW_BANK_FIRST_KWH_MAX)
            if not at_startup:
                log(f"[Manager] Bank-first export hold: ON - daytime export waits for "
                    f"{gate:.0f}% SOC on days forecast below {clamped:.1f} kWh "
                    f"(set the threshold to 0 to disable).")
            if max_kwh > SOLAR_OVERFLOW_BANK_FIRST_KWH_MAX:
                log(f"[Manager] Bank-first threshold {max_kwh:.1f} kWh is above the "
                    f"{SOLAR_OVERFLOW_BANK_FIRST_KWH_MAX:.0f} kWh clamp and has been "
                    f"capped there.", level="WARNING")
            elif clamped >= 65.0:
                log(f"[Manager] Bank-first threshold {clamped:.1f} kWh is higher than any "
                    f"day this system has ever produced, so export will be held on "
                    f"essentially every day. Intended?", level="WARNING")
        except Exception as exc:
            self.logger.debug(f"[BankFirst] setting announcement skipped: {exc!r}")
