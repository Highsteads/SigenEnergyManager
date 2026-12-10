#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_vpp.py
# Description: The VPP and Axle methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The VPP and Axle methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 2 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, vpp_log, indigo,
datetime, the constants, the helper modules) is a global of plugin.py, and the tests
replace those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about
two hundred times. So plugin.py calls _bind_to_plugin_globals(VppMixin, globals()) right
after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_vpp.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class VppMixin:
    def _retry_vpp_handback(self):
        """Re-assert Self Consumption after a VPP hand-back that was never confirmed.

        Bounds the exposure at one 10s tick instead of the 60s manager
        cycle. Deliberately small and self-terminating:

          * it only ever writes the SAFE baseline (0x02, no limits), which is what
            the manager would ask for in this state anyway, so a spurious run
            costs nothing;
          * it clears the flag the moment a write is confirmed, so it cannot spin;
          * it is gated on the state machine being genuinely IDLE with no import
            or export engaged, so it can never fight a new window. _vpp_transition
            clears the flag on any engagement as well — belt and braces, because
            re-asserting 0x02 during a live export would cost a paid window.

        Not a general retry framework. Predbat's #4477 ended by DELETING the
        machinery its own earlier rounds had added; the lesson taken here is to
        confirm the one write that matters and stop there.
        """
        # Review 06-12-2026 (audit of batch C): the floors debt can outlive the
        # Self Consumption debt. If the link dropped during the ceiling or floor
        # write, vpp_handback_pending was already False and this returned at
        # once, so the debt waited for some later, unrelated hand-back. Either
        # debt now carries the retry, behind the same gates.
        pending = bool(self.store.get("vpp_handback_pending"))
        owed    = bool(self.store.get("handback_floors_owed"))
        if not (pending or owed):
            return
        if self.store.get("vpp_state", VPP_IDLE) != VPP_IDLE:
            self._drop_handback_debt()
            return
        if self.store.get("export_active") or self.store.get("import_active"):
            self._drop_handback_debt()
            return
        # Review 06-12-2026: pause and sleep can now leave a debt that outlives
        # them (the inverter offline throughout). A Flux claim sets neither flag
        # above, so it is asked for by name: Flux hands back for itself,
        # confirmed, when it lets go.
        if self._flux_owns_control():
            self._drop_handback_debt()
            return
        if not (self.modbus and self.modbus.connected):
            return          # nothing to do until the socket is back
        if not pending:
            # Self Consumption was confirmed on an earlier pass; only the floors
            # and the ceiling are still owed, and the link is back.
            self._settle_handback_floors()
            return
        if self.modbus.set_self_consumption():
            self.store["vpp_handback_pending"] = False
            vpp_log("[VPP] Hand-back to Self Consumption confirmed on retry - "
                "inverter is back on the safe baseline.")
            self._settle_handback_floors()

    def _drop_handback_debt(self):
        """Something else has the inverter: it writes its own mode and floors, so
        neither the Self Consumption debt nor the floors debt is owed any more."""
        self.store["vpp_handback_pending"] = False
        self.store["handback_floors_owed"] = False

    def _settle_handback_floors(self):
        """Finish a pause or sleep that could not reach the inverter (review 06-12-2026).

        Self Consumption clears the forced mode and the power limits, but not the
        discharge floors or the charge ceiling. The online pause resets those in
        the same breath (_disengage_to_safe_baseline step 2); a pause with Modbus
        offline could not, and while paused the manager's verify pass, which would
        correct them, does not run. So a raised Axle or flood floor, or an import's
        charge ceiling, stayed on the inverter for the whole hands-off period.

        Written ONCE, behind the confirmed Self Consumption. The debt is kept only
        if the link has dropped again by the end, so a refused write cannot repeat
        every 10 s; a floor that is still wrong then is the verify pass's to mend.
        """
        if not self.store.get("handback_floors_owed"):
            return
        ceiling_ok = False
        try:
            ceiling_ok = bool(self.modbus.set_charge_cutoff(100.0))
        except self.StopThread:
            raise
        except Exception as exc:                                # noqa: BLE001
            log(f"[Manager] The charge ceiling could not be put back to 100% after "
                f"the pause: {exc}", level="WARNING")
        floor = None
        try:
            floor = self._write_policy_floors()
        except self.StopThread:
            raise
        except Exception as exc:                                # noqa: BLE001
            log(f"[Manager] The discharge floor could not be reset after the pause: "
                f"{exc}", level="WARNING")
        if self.modbus and self.modbus.connected:
            self.store["handback_floors_owed"] = False
            if ceiling_ok and floor is not None:
                log(f"[Manager] The inverter is back, so the pause is now complete on "
                    f"it: the discharge floor is reset to {floor:.0f}% and the charge "
                    f"ceiling to 100%.")
            else:
                log("[Manager] The inverter is back, but it did not take the floor "
                    "and ceiling reset that the pause owed. Not sent again: check the "
                    "discharge floor and the charge ceiling in the Sigen app.",
                    level="WARNING")

    def _compute_vpp_reserved_kwh(self):
        """Pre-compute kWh that must be reserved for an upcoming VPP event."""
        vpp_state = self.store.get("vpp_state", VPP_IDLE)
        vpp_event = self.store.get("vpp_event") or {}
        if vpp_state in (VPP_ANNOUNCED, VPP_PRE_CHARGING) and vpp_event:
            max_export_kw = _max_export_kw(self)
            duration_hrs  = vpp_event.get("duration_hrs", 1.0)
            return max_export_kw * duration_hrs / VPP_DISCHARGE_EFFICIENCY
        return 0.0

    def _compute_vpp_export_by_date(self):
        """Return (today_kwh, tomorrow_kwh) — Axle export expected on each local date.

        Used by flood prevention to subtract VPP export from refill-day capacity.
        Future-only: an ACTIVE event's elapsed portion is not counted (SOC already
        reflects it). Pro-rated for events that span local midnight.

        Counts only ANNOUNCED / PRE_CHARGING / ACTIVE states — COOLING_OFF means
        the export is already complete and reflected in SOC.
        """
        vpp_state = self.store.get("vpp_state", VPP_IDLE)
        vpp_event = self.store.get("vpp_event") or {}
        if not vpp_event or vpp_state not in (VPP_ANNOUNCED, VPP_PRE_CHARGING, VPP_ACTIVE):
            return (0.0, 0.0)

        start = vpp_event.get("start_time")
        end   = vpp_event.get("end_time")
        if start is None or end is None:
            return (0.0, 0.0)

        max_export_kw = _max_export_kw(self)

        now_local   = _london_now()
        start_local = _to_london(start)   # naive values are returned unchanged
        end_local   = _to_london(end)

        # Future-only: clip to "from now"
        effective_start = max(start_local, now_local)
        if effective_start >= end_local:
            return (0.0, 0.0)

        today_date    = now_local.date()
        tomorrow_date = today_date + timedelta(days=1)

        today_hours    = self._vpp_overlap_hours(effective_start, end_local, today_date)
        tomorrow_hours = self._vpp_overlap_hours(effective_start, end_local, tomorrow_date)

        return (
            round(today_hours    * max_export_kw, 3),
            round(tomorrow_hours * max_export_kw, 3),
        )

    @staticmethod
    def _vpp_overlap_hours(start_dt, end_dt, date_obj):
        """Return overlap hours between [start_dt, end_dt] and local date date_obj.

        start_dt and end_dt are local-time datetimes (tz-aware if pytz available).
        Returns 0.0 if no overlap, otherwise the duration of the overlap in hours.
        """
        day_start = start_dt.replace(
            year=date_obj.year, month=date_obj.month, day=date_obj.day,
            hour=0, minute=0, second=0, microsecond=0,
        )
        day_end = day_start + timedelta(days=1)
        overlap_start = max(start_dt, day_start)
        overlap_end   = min(end_dt,   day_end)
        if overlap_end <= overlap_start:
            return 0.0
        # Review 06-12-2026 (finding 110): the length is ELAPSED time. Two aware
        # datetimes in the same zone subtract as wall-clock values, so a window
        # across the hour the clocks change came out an hour long or short. The
        # day's edges above stay local midnights; only the subtraction moves to
        # UTC. Naive values (no zone library at all) are left as they were.
        if overlap_start.tzinfo is not None and overlap_end.tzinfo is not None:
            overlap_start = overlap_start.astimezone(timezone.utc)
            overlap_end   = overlap_end.astimezone(timezone.utc)
        return (overlap_end - overlap_start).total_seconds() / 3600.0

    def _verify_vpp_export_registers(self, ems_mode=None, charge_w=None,
                                     discharge_w=None):
        """Check the self-driven export's registers, and re-assert any that drifted.

        Called from TWO places, deliberately, and they interleave (measured
        05-Sep-2026 over a live window: verify then snapshot 39-48s later, then
        verify ~20s after that, so the mode is actually checked every 20-45s
        rather than every 60):
          - _verify_ems_registers(), on the 60s manager cycle, reading fresh.
          - _log_vpp_snapshot(), on the 60s VPP cycle, passing the three
            registers it has JUST read for the JSONL record.

        The second caller is why the arguments exist. That snapshot read the
        mode, the charge limit and the discharge limit every minute of every
        window and did nothing with them but write them to a file — so a drift
        landing in a snapshot sat there, recorded and unacted on, until verify's
        next pass. Passing them in closes that gap for FREE: no extra Modbus
        transaction, and at the 1000ms throttle every avoided read is worth
        having during a window.

        Any argument left None is read here, so the no-argument call behaves
        exactly as the inlined block did before v5.91.0.

        ONE set of rules, in one place. Previously the expectations lived only
        inside _verify_ems_registers and the snapshot had no opinion at all;
        two copies would have been free to disagree about which registers may
        be written mid-window, and that question has an expensive wrong answer
        (see the 10-Apr-2026 note below).
        """
        if not self.modbus or not self.modbus.connected:
            return
        # The state guard lives HERE rather than at the call sites. It used to be
        # the elif condition in _verify_ems_registers; now that a second caller
        # exists, a check that RE-ASSERTS an export mode must be unable to fire
        # outside a live export window whoever calls it. It covers a Saving Session
        # as well as a VPP window — a driven export that nothing verifies is exactly
        # the gap this function was written to close.
        if not self._driven_export_owns_registers():
            return
        if not self.store.get("export_active"):
            return

        inv_max_w  = int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000)
        mode_names = {0x02: "Self Consumption", 0x03: "Charge Grid First",
                      0x05: "Discharge PV First", 0x06: "Discharge ESS First"}

        # During the self-driven window the export mode is written once at
        # VPP_ACTIVE entry and the manager's ACTION_VPP_EXPORT guard does not
        # re-write it. Maintain the chosen mode (0x05 daytime / 0x06 dark)
        # here so a transient drift self-heals. Mode register, PLUS the bank
        # sub-mode's own charge cap (see below) — and nothing else. A stray
        # write of any OTHER limit once caused a brief 2 kW grid import
        # (10-Apr-2026), which is why the general limit block in
        # _verify_ems_registers still skips the whole window.
        expected_mode = self.store.get("vpp_export_mode", 0x06)
        actual_mode   = ems_mode if ems_mode is not None else self.modbus.read_ems_mode()
        if actual_mode is not None and actual_mode != expected_mode:
            log(
                f"[Verify] VPP export mode drift: inverter={mode_names.get(actual_mode, actual_mode)} "
                f"expected={mode_names.get(expected_mode, expected_mode)} - re-asserting",
                level="WARNING",
            )
            self.modbus.set_remote_ems_mode(expected_mode)

        # ONE exception to "mode register only": the bank sub-mode's charge
        # cap. In bank (0x02) the cap IS the export mechanism — it is what
        # stops the inverter soaking the PV surplus into the battery instead
        # of sending it to the grid. If it drifted up to inverter max the
        # export would fall to ~0 and NOTHING above would notice, because the
        # mode register would still read a correct 0x02. _drive_vpp_export
        # only rewrites the cap when the surplus moves by >300 W, so a drift
        # could stand for the rest of the window — a silently unpaid event.
        #
        # This does not reopen the 10-Apr-2026 incident: that was the
        # solar-overflow cap being written back over a VPP window. Here the
        # expected value is the VPP driver's own cap, and the check only runs
        # while bank is the live sub-mode. The 0x05/0x06 limits stay untouched
        # (they are static for the window, and the snapshots record them).
        if self.store.get("vpp_export_submode") == "bank":
            expected_cap_w = self.store.get("vpp_bank_charge_cap_w", -1)
            if expected_cap_w is not None and expected_cap_w >= 0:
                actual_cap_w = charge_w if charge_w is not None else self.modbus.read_charge_limit()
                if actual_cap_w is not None and abs(actual_cap_w - expected_cap_w) > 300:
                    log(
                        f"[Verify] VPP bank charge-cap drift: inverter={actual_cap_w}W "
                        f"expected={expected_cap_w}W - re-asserting (export would "
                        f"otherwise be banked instead of sold)",
                        level="WARNING",
                    )
                    self.modbus.set_charge_limit(expected_cap_w, quiet=True)

        # And the DISCHARGE sub-mode's own registers (v5.57.0). Same argument
        # as the bank cap, in the other sub-mode:
        #   - daytime_export pins charge=0, because in 0x05 an OPEN charge
        #     limit lets high PV charge the battery INSTEAD of exporting —
        #     the v5.29.0 missed-dispatch failure. A failed or externally
        #     reverted write resurrects it with the mode register reading a
        #     perfectly correct 0x05, so nothing above notices. Dark windows
        #     never pin charge (PV is zero, the register is irrelevant), so
        #     only the daytime latch asserts it.
        #   - both discharge modes wrote discharge=inv_max, and the
        #     docstring above has promised "export_active: discharge limit
        #     = inverter max" since v5.16 while this branch skipped the
        #     whole window. A stale lower cap (a failed night_export write,
        #     or anything external) throttles the paid export for the
        #     remaining window with nothing to heal it.
        # Neither write can cause a grid import — a charge cap of 0 blocks
        # charging, and the discharge limit is the register the drive
        # itself wrote — so the 10-Apr-2026 rule is not reopened.
        elif self.store.get("vpp_export_submode") == "discharge":
            actual_dis_w = discharge_w if discharge_w is not None else self.modbus.read_discharge_limit()
            if actual_dis_w is not None and abs(actual_dis_w - inv_max_w) > 200:
                log(
                    f"[Verify] VPP discharge-limit drift: inverter={actual_dis_w}W "
                    f"expected={inv_max_w}W - re-asserting (a low cap throttles "
                    f"the paid export)",
                    level="WARNING",
                )
                self.modbus.set_discharge_limit(inv_max_w)
            if self.store.get("vpp_is_daytime"):
                actual_chg_w = charge_w if charge_w is not None else self.modbus.read_charge_limit()
                if actual_chg_w is not None and actual_chg_w > 300:
                    log(
                        f"[Verify] VPP daytime-discharge charge cap drift: "
                        f"inverter={actual_chg_w}W expected=0W - re-asserting "
                        f"(open charge limit in 0x05 banks PV instead of "
                        f"exporting it - the v5.29.0 failure)",
                        level="WARNING",
                    )
                    self.modbus.set_charge_limit(0, quiet=True)

    # ================================================================
    # VPP State Machine
    # ================================================================

    def _vpp_poll_interval(self):
        """Return adaptive VPP poll interval.

        ACTIVE polls at 60s so the self-driven export window is tracked closely.
        """
        state = self.store["vpp_state"]
        event = self.store["vpp_event"]

        if state == VPP_ACTIVE:
            return VPP_POLL_ACTIVE_INTERVAL

        if event and state in (VPP_ANNOUNCED, VPP_PRE_CHARGING):
            start = event.get("start_time")
            if start:
                hours_away = (start - datetime.now(timezone.utc)).total_seconds() / 3600.0
                if hours_away <= 2.0:
                    return VPP_POLL_ACTIVE_INTERVAL

        return VPP_POLL_NORMAL_INTERVAL

    def _record_vpp_api_status(self, error):
        """Record the outcome of the latest Axle poll and surface a lasting failure.

        get_next_event() returns None for BOTH "no event scheduled" and a hard
        failure, so an unhealthy feed looks exactly like a quiet week. Axle
        revoked this install's token some time after 15-Jun-2026 and the plugin
        polled a dead endpoint for six weeks in complete silence — the VPP page
        simply read "Standby" throughout. This is what makes that state visible.

        A first failure is a Warning. The third in a row is an Error, repeated
        hourly (or when the failure changes), so a sustained outage costs one
        line an hour rather than one every 10 min.
        """
        prev = self.store.get("vpp_api_error")
        self.store["vpp_api_error"] = error

        if error:
            self.store["vpp_api_fails"] = self.store.get("vpp_api_fails", 0) + 1
            now   = time.time()
            fails = self.store["vpp_api_fails"]
            # 5.145.1: one missed poll is a Warning. On 09-Nov-2026 a single poll
            # failed while the router rebooted and was paged an hour later as an
            # error. It is an Error from the third failure in a row, said once
            # there and then hourly, so a dead feed is still never silent.
            if fails < VPP_API_ERROR_AFTER_FAILS:
                if error != prev:
                    vpp_log(f"[VPP] Axle poll missed - {error}. This is failure "
                            f"{fails} in a row; it becomes an error at "
                            f"{VPP_API_ERROR_AFTER_FAILS}.", "WARNING")
            elif (fails == VPP_API_ERROR_AFTER_FAILS or error != prev
                    or now - self.store.get("vpp_api_logged", 0.0) >= 3600.0):
                self.store["vpp_api_logged"] = now
                vpp_log(f"[VPP] Axle poll failing - {error}. That is {fails} "
                        f"failures in a row.", "ERROR")
        else:
            if prev:
                _n = self.store.get("vpp_api_fails", 0)
                # The Error half went to the event log, so the all-clear must
                # too, or the log's last word on the subject stays an error.
                vpp_log(f"[VPP] Axle poll recovered after {_n} failed "
                        f"poll{'' if _n == 1 else 's'} - API reachable again",
                        event=_n >= VPP_API_ERROR_AFTER_FAILS)
            self.store["vpp_api_fails"]  = 0
            self.store["vpp_api_logged"] = 0.0
            self.store["vpp_api_last_ok"] = time.time()

    def _record_vpp_ledger_status(self, problem):
        """Surface an earnings ledger that has stopped being fed.

        The exact twin of _record_vpp_api_status above, for the other Axle feed.
        That one exists because a dead events endpoint "looks exactly like a
        quiet week" — this install polled a revoked token for six weeks in
        silence. The LEDGER had no such guard at all: `axle_age_days` has been
        computed on every summary since the ledger shipped and rendered by
        nothing, and the only warning lived inside a menu item the user has to
        fire by hand. On 05-Sep-2026 the Axle side was 17.2 days old and not one
        thing on this system had said so.

        A ledger that is merely OLD is not a fault — Axle settle days behind an
        event, and a quiet fortnight with no events is normal. What is a fault is
        nobody being able to tell the difference between "no events lately" and
        "the feed stopped". So the message names the age and says what to do.

        Logs on the first occurrence and hourly thereafter, and logs an explicit
        recovery line when it clears — silence on recovery would leave the last
        word on the subject being an error.
        """
        prev = self.store.get("vpp_ledger_stale") or ""
        self.store["vpp_ledger_stale"] = problem or ""

        if problem:
            # ONCE, on change. Not hourly: nothing here can fix itself without a
            # human, so a repeat is a nag rather than news - it fired five times
            # in one hour on 05-Sep-2026 and would have done so for ever. The
            # current state is on the device as ledgerStatus for anyone looking.
            if problem != prev:
                vpp_log(f"[VPP] Earnings ledger not being fed - {problem}. Import the "
                    f"latest figures with Plugins > SigenEnergyManager > Import Axle "
                    f"Ledger, or check the Axle account page.", "WARNING")
        else:
            if prev:
                vpp_log("[VPP] Earnings ledger is being fed again - fresh figures "
                        "imported.", event=True)
            self.store["vpp_ledger_logged"] = 0.0

        # Push the change to the device the moment it happens, rather than waiting
        # for the next VPP poll. _update_vpp_device runs from _poll_vpp at tick
        # stage 6 and this check is stage 12b, so on the tick that first finds the
        # ledger stale the device has ALREADY been written with the old verdict —
        # and the next VPP poll is up to ten minutes away while idle. That left the
        # log saying "not being fed" and the control page saying "being fed" at the
        # same moment, which is worse than either alone. Same stage-ordering trap as
        # the midnight rollover reading state a later stage owns.
        # Only on a CHANGE, so this costs nothing on the overwhelming majority of
        # checks, and guarded so a device write can never break status recording.
        if (problem or "") != prev:
            try:
                self._update_vpp_device()
            except Exception as exc:
                self.logger.debug(f"[VPP] Ledger status device refresh skipped: {exc}")

    def _merge_axle_payload(self, payload):
        """Merge one Axle account payload into the ledger. Returns added count.

        Lifted out of importAxleLedger in v5.92.0 so there is ONE merge path.
        The plugin's own comment beside the ledger has always said Axle's rows
        "arrive through ONE importer", but the load/merge/save/invalidate
        sequence lived inline in a menu callback — so any automated feed would
        have had to copy it, including the cache reset that three dashboard
        pages depend on. Now the feed is a call, not a second copy.

        REFUSES a ledger that failed to load. save_ledger drops the load_error
        marker and rewrites the file wholesale, so merging over an unparseable
        ledger would destroy both the evidence and whatever was still in it.
        """
        path   = self._vpp_ledger_path()
        ledger = _vpp_ledger.load_ledger(path)
        if ledger.get("load_error"):
            raise RuntimeError(
                f"refusing to merge over a ledger that did not parse "
                f"({ledger['load_error']}) - fix or move {path} first")
        skipped = _vpp_ledger.unidentified_transactions(payload)
        ledger, added = _vpp_ledger.import_axle_payload(ledger, payload)
        _vpp_ledger.save_ledger(path, ledger)
        self._vpp_ledger_cache = None
        # The importer cannot file a payment with no id (it could not tell it
        # from the same payment twice), and on 06-Nov-2026 it skipped four and
        # still reported success. Say so, with the remedy.
        if skipped:
            rows = "payment" if skipped == 1 else "payments"
            verb = "it was" if skipped == 1 else "they were"
            vpp_log(f"[VPP] {skipped} {rows} in that Axle data had no transaction ID, so "
                    f"{verb} left out of the ledger. Copy each payment from the account "
                    f"page whole, including its transaction_id, and import again.",
                    "WARNING")
        # A successful merge is exactly what clears a staleness warning, and
        # waiting up to six hours for the next tick to notice would leave the
        # log contradicting the screen.
        self._check_ledger_freshness()
        # New settlement figures are exactly when a divergence becomes knowable.
        try:
            self._check_settlement_divergence()
        except Exception as exc:
            self.logger.debug(f"[VPP] Settlement divergence check skipped: {exc}")
        return added

    def _poll_axle_account(self):
        """Read the Axle account directly, in two layers.

        OFF BY DEFAULT, like the mail scan and for the same reason: this is a
        published plugin and it reads the user's own Mail store to find the
        sign-in link Axle put there. Nothing is stored and nothing is typed -
        the link expires on its own after seven days.

        Axle's emails stopped carrying that link in late October 2026: the last
        was 13-Oct, and the five sent since 27-Oct have a bare account URL. So
        this finds nothing unless Axle bring it back. The money does not depend
        on it - `_scan_axle_mail` filed the 27-Oct event from its results email.

        THE TWO LAYERS ARE DELIBERATELY NOT ONE CALL. `events` is ordinary JSON
        from Axle's own published API and tells us WHICH events are settled;
        the account payload carries the money but rides on a web framework's
        internal encoding. Fetching events FIRST and merging it regardless
        means that when the money fetch breaks - and one day it will - the
        ledger still knows a settled event exists, `_check_unsettled_money`
        still speaks, and the failure is loud instead of silent.
        """
        if not _as_bool(self.pluginPrefs.get("axleReadAccount"), False):
            return
        if not _as_bool(self.pluginPrefs.get("axleEnabled"), False):
            return

        # Review 06-12-2026 (finding 50): once an account has been read for a
        # site, only a sign-in link for THAT site is used. The link is found in a
        # mailbox and its claims are read without the signature, so the first
        # site read is the one this ledger belongs to; a link for any other site
        # would merge somebody else's events and balance into it.
        held  = self.store.get("axle_site_id") or None
        if held and not _axle_account.valid_site_id(held):
            held = None
        # The mailbox is walked ONCE and both questions are asked of the same
        # list (audit of batch E): a mismatch used to walk the whole Mail store a
        # second time to find out that the other site's link was there.
        tokens = list(_axle_account.iter_mail_tokens())
        found  = _axle_account.newest_live_token(iterator=tokens, site_id=held)
        if not found and held and _axle_account.newest_live_token(iterator=tokens):
            # The plugin does NOT forget the site by itself. The link comes out of
            # a mailbox and its claims are read unsigned, so a mail that merely
            # looks like Axle's would then move this ledger to somebody else's
            # account: the thing finding 50 closed. A person has to say so, and
            # the steps below are the ones that work: the plugin writes the site it
            # holds back to the file when it stops, so the file is changed while
            # the plugin is stopped. An empty entry is not loaded at the next start.
            self._note_account_problem(
                "the only live Axle sign-in link in Apple Mail is for a different site "
                "from the one this ledger has been read for, so it was not used. If "
                "Axle have moved the account to a new site, three steps in this order: "
                "stop the plugin (disable it), then open accumulators.json in the "
                "plugin's data folder and change the axle_site_id entry to an empty "
                "text (\"axle_site_id\": \"\"), then start the plugin again. Changing "
                "the file while the plugin runs does nothing, because the plugin "
                "writes the old site back when it stops")
            return
        if not found:
            # Known and permanent unless Axle bring the link back, so it is
            # recorded, not logged: the warning came back at every plugin
            # start and CliveS asked for it to go (25-Nov-2026). A read that
            # is attempted and fails still warns, below.
            self._note_account_problem(
                "no live Axle sign-in link was found in Apple Mail on this Mac - "
                "Axle's emails stopped carrying one in late October 2026. Each event's "
                "earnings still arrive from their results email, so only the balance "
                "shown can fall behind", quiet=True)
            return
        token, expires, site_id = found

        events = _axle_account.fetch_events(site_id, token)
        if events["events"] is None:
            self._note_account_problem(events["note"])
            return

        # Layer 1 lands on its own, before the fragile half is even attempted.
        try:
            self._merge_axle_payload({"events": events["events"]})
        except Exception as exc:
            self._note_account_problem(f"the event list could not be filed ({exc})")
            return
        self._note_account_problem("")
        if not held:
            self.store["axle_site_id"] = site_id      # saved with the accumulators
        vpp_log(f"[VPP] Axle account read: {len(events['events'])} event(s), "
                f"sign-in link good until {_local_time(expires, '%d/%m %H:%M')}.")

        # Layer 2. A failure here is reported and survivable - layer 1 has
        # already told the ledger which events Axle consider settled.
        account = _axle_account.fetch_account(site_id, token)
        if account["payload"] is None:
            self._note_money_problem(account["note"])
        else:
            try:
                added = self._merge_axle_payload(account["payload"])
                self._note_money_problem("")
                if added:
                    vpp_log(f"[VPP] Axle account read brought in {added} new "
                            f"settlement figure(s).", event=True)
            except Exception as exc:
                self._note_money_problem(f"the account figures could not be filed ({exc})")

        try:
            self._check_unsettled_money()
        except Exception as exc:
            self.logger.debug(f"[VPP] Unsettled-money check skipped: {exc}")

    def _note_account_problem(self, problem, quiet=False):
        """Report a failing account read, once and then on change only.

        `quiet` records the problem without a log line, for the one cause
        that is already known and that nobody can act on.
        """
        prev = self.store.get("axle_account_problem") or ""
        self.store["axle_account_problem"] = problem or ""
        if problem:
            if problem != prev and not quiet:
                vpp_log(f"[VPP] Axle account could not be read - {problem}.", "WARNING")
        elif prev:
            vpp_log("[VPP] Axle account is readable again.", event=True)

    def _note_money_problem(self, problem):
        """Report a failing MONEY read separately from a failing account read.

        Separate because the remedies differ and lumping them would hide the
        interesting case: the event list working while the figures do not means
        the account payload's encoding has moved, which is a plugin fix, not
        anything the user can do.
        """
        prev = self.store.get("axle_money_problem") or ""
        self.store["axle_money_problem"] = problem or ""
        if problem:
            if problem != prev:
                vpp_log(f"[VPP] Axle settled figures could not be read - {problem}. "
                        f"Which events have been settled is still known, so nothing "
                        f"is lost track of.", "WARNING")
        elif prev:
            vpp_log("[VPP] Axle settled figures are readable again.", event=True)

    def _check_unsettled_money(self):
        """Warn when Axle say an event is settled but we hold no figure for it.

        THE POINT OF THIS CHECK IS THAT IT IS POSITIVE. It rests on Axle's own
        `settled_via`, so it is not inferring a fault from an absence - it is
        repeating back something Axle have stated. That is what makes it able
        to catch the 12-Sep-2026 fault, where the feed was dead, every staleness
        measure read healthy, and the only evidence anywhere was Axle saying
        "settled" about two events we had no money for.

        Latched per window, so a figure that genuinely never arrives says so
        once rather than every six hours.
        """
        ledger  = _vpp_ledger.load_ledger(self._vpp_ledger_path())
        if ledger.get("load_error"):
            return
        missing = _axle_account.settled_without_figures(ledger)
        seen    = self.store.setdefault("vpp_settled_unpaid_seen", set())

        for start in missing:
            if start in seen:
                continue
            seen.add(start)
            # settled_without_figures returns ISO strings; _local_time wants a
            # datetime, and an unparseable one must not stop the warning.
            try:
                when = _local_time(datetime.fromisoformat(start), "%d %b %Y %H:%M")
            except (TypeError, ValueError):
                when = str(start)
            vpp_log(f"[VPP] Axle have settled the {when} event but no payment figure has "
                    f"reached the ledger, so the earnings shown are short. Look for Axle's "
                    f"results email for that event, or import the figures by hand.",
                    "WARNING")

        # Drop anything that has since been paid, so a later recurrence warns again.
        for start in list(seen):
            if start not in missing:
                seen.discard(start)

    def _scan_axle_mail(self):
        """Import any Axle settlement mail sitting in the local Mail store.

        OFF BY DEFAULT, and it must stay that way. This plugin is published, and
        reading someone's personal mail store is not a thing to start doing
        because they upgraded. The pref says plainly what it reads.

        There is no mailbox login here and no credential anywhere: Apple Mail has
        already downloaded the messages under the user's own account, and the
        plugin host can read them. That is the whole reason to prefer this over
        an IMAP account — nothing to store, nothing to rotate, nothing to leak.

        Re-importing is free: the merge is keyed on the event window, so the same
        message parsed a hundred times still yields one row. That is deliberate,
        because it means no bookkeeping of what has already been seen can drift.
        """
        if not _as_bool(self.pluginPrefs.get("axleScanMail"), False):
            return
        if not _as_bool(self.pluginPrefs.get("axleEnabled"), False):
            return

        roots = _axle_email.mail_roots()
        if not roots:
            self._note_mail_scan_problem(
                "no Apple Mail store found on this Mac, so there is nothing to read")
            return

        seen = imported = refused = 0
        for sender, subject, body, received in _axle_email.iter_settlement_messages():
            seen += 1
            note = self._ingest_settlement_email(sender, subject, body, received)
            if note:
                refused += 1
            else:
                imported += 1

        if seen == 0:
            self._note_mail_scan_problem(
                "no Axle settlement emails found in the Mail store - check Mail is "
                "still downloading them, and that this Mac holds the account they go to")
        else:
            self._note_mail_scan_problem("")
            self.logger.debug(f"[VPP] Mail scan: {seen} settlement message(s), "
                              f"{imported} usable, {refused} not.")

    def _note_mail_scan_problem(self, problem):
        """Report a mail scan that is finding nothing, once and then hourly.

        A scan that silently returns nothing is indistinguishable from a quiet
        month of no events - the same trap the events feed and the ledger have
        each been caught by, so it gets the same treatment.
        """
        prev = self.store.get("mail_scan_problem") or ""
        self.store["mail_scan_problem"] = problem or ""
        if problem:
            if problem != prev:      # once, on change - see _record_vpp_ledger_status
                vpp_log(f"[VPP] Axle mail scan found nothing - {problem}.", "WARNING")
        else:
            if prev:
                vpp_log("[VPP] Axle mail scan is finding settlement emails again.",
                        event=True)
            self.store["mail_scan_logged"] = 0.0

    def _check_settlement_divergence(self):
        """Warn when a paid window did not go the way we think it did.

        WHY. On 21-May-2026 a BST/UTC mix-up drove the export a full hour late.
        Axle settled 0.04 kWh; the only reason anything was earned is that the
        driver starts two minutes before the window opens, so a sliver landed
        inside it. Nothing compared what we drove against what was paid, so it
        surfaced weeks later when a human read the settlement email.

        THE FIRST VERSION OF THIS CHECK COULD NOT HAVE CAUGHT THAT, and the
        ledger proves it. It compared our in-window export against Axle's
        settled figure - but both are integrated over the SAME hour, so when the
        export runs at the wrong time both fall together and agree. Run against
        the real 11-Aug-2026 over-run, where the window failed to stop and
        3.052 kWh went outside the paid hour, that comparison returns 0.198 kWh
        - dead centre of the healthy band. A meter-agreement check wearing a
        timing check's name, and worse than nothing because silence reads as
        confidence.

        The question that actually matters is: DID WHAT WE DROVE LAND INSIDE THE
        PAID HOUR? That is run_kwh against window_kwh, both of which the ledger
        has held all along. Measured over the eight driven events on disk:

            healthy   92.5% to 97.0% inside, gap 0.226 to 0.323 kWh
            11-Aug    56.7% inside, gap 3.052 kWh

        The gap is the driver's deliberate two minutes either side, so it is
        roughly constant while the fraction is scale-free - which matters,
        because a 30-minute event is worth at most 2 kWh and any flat kWh gate
        big enough to clear the noise would swallow the whole event. Both
        conditions must hold: a real gap AND a poor fraction. Either alone
        false-alarms, on a tiny event and on a long clean one respectively.

        Four distinct faults, each said in its own words rather than lumped:
          1. we exported outside the paid window (the 21-May fault);
          2. Axle's meter and ours disagree about the same hour;
          3. Axle settled an event we have no measurement of at all;
          4. we drove a window but cannot tell how much landed inside it.
        """
        try:
            path   = self._vpp_ledger_path()
            ledger = _vpp_ledger.load_ledger(path)
            # NOT _vpp_ledger_summary(): that caps at the 12 newest events while
            # this looks back 45 days, so a busy spell would push an unsettled
            # event off the list before its figure arrived.
            summary = _vpp_ledger.summarise(ledger, recent=500)
        except Exception as exc:
            self.logger.debug(f"[VPP] Settlement check skipped: {exc}")
            return

        warned = self.store.setdefault("settlement_warned", set())
        before = len(warned)
        cutoff = datetime.now(timezone.utc) - timedelta(days=SETTLEMENT_CHECK_DAYS)

        for ev in (summary.get("events") or []):
            key = str(ev.get("start"))[:16]
            if not key or key in warned:
                continue
            # A hand-typed drop-file row can carry a naive timestamp. Comparing
            # naive to aware raises, and the caller swallows it to DEBUG - so one
            # bad row would silently stop the whole guard. Treat naive as UTC,
            # which is what vpp_ledger's own parser does.
            try:
                start = datetime.fromisoformat(str(ev.get("start")))
            except (TypeError, ValueError):
                continue
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if start < cutoff:
                continue

            run   = ev.get("run_kwh")
            ours  = ev.get("our_kwh")
            paid  = ev.get("paid_kwh")
            diff  = ev.get("diff_kwh")
            when  = ev.get("start_local") or _local_time(start, "%d/%m %H:%M")

            # 1. THE TIMING FAULT. Scale-free, so a short event is covered.
            if run and ev.get("in_window") and ours is not None:
                gap = run - ours
                inside = (ours / run) if run > 0 else 1.0
                if gap >= SETTLEMENT_OUTSIDE_KWH and inside < SETTLEMENT_INSIDE_FRACTION:
                    warned.add(key)
                    vpp_log(
                        f"[VPP] Most of an export missed its paid hour. On {when} we sent "
                        f"out {run:.2f} kWh altogether but only {ours:.2f} kWh of it landed "
                        f"inside the window Axle pay for - {inside * 100:.0f}%, where a normal "
                        f"event is above 92%. The other {gap:.2f} kWh earned the ordinary "
                        f"export rate instead. That usually means the export ran at the wrong "
                        f"time rather than anything being broken on the battery.", "WARNING")
                    continue

            # 2. THE METERS DISAGREE about the same hour. Different fault, and
            #    the flat threshold is right here: the offset is absolute and
            #    does not scale (see SETTLEMENT_DIVERGENCE_KWH).
            if diff is not None and abs(diff) >= SETTLEMENT_DIVERGENCE_KWH:
                warned.add(key)
                short = "less" if diff > 0 else "more"
                vpp_log(
                    f"[VPP] Axle settled a different amount from the one we measured. On "
                    f"{when} we recorded {ours:.2f} kWh inside the paid hour and they "
                    f"settled {paid:.2f} kWh, {abs(diff):.2f} kWh {short}. Events they pay "
                    f"from the house meter normally agree with ours to within 0.02 kWh, "
                    f"so a gap this size is worth querying with them.", "WARNING")
                continue

            # 3. THEY PAID FOR A WINDOW WE HAVE NO MEASUREMENT OF. No floor on
            #    the amount: a settled row means the event was real, and the
            #    21-May row Axle settled was 0.036 kWh - the very shape a floor
            #    would have muted.
            if ev.get("settled") and paid is not None and ours is None:
                warned.add(key)
                vpp_log(
                    f"[VPP] Axle settled an event this plugin never recorded driving. They "
                    f"paid for {paid:.2f} kWh on {when} and there is no measurement of ours "
                    f"for that window at all, so the export may have been missed altogether "
                    f"or the plugin may have been stopped at the time.", "WARNING")
                continue

            # 4. WE DROVE IT BUT CANNOT CHECK IT. Snapshots lost or too few to
            #    integrate, so our_kwh fell back to the run total and neither
            #    check above can speak. Absent is not agreement.
            if run and not ev.get("in_window"):
                warned.add(key)
                vpp_log(
                    f"[VPP] Cannot tell whether the {when} export landed in its paid hour. "
                    f"We drove {run:.2f} kWh but the per-minute record for that window is "
                    f"missing or too short to add up, so there is nothing to check Axle's "
                    f"figure against.", "WARNING")

        # Persist AT ONCE when the latch grows rather than waiting out the
        # five-minute accumulator tick. A warning raised and then lost to a
        # restart in the gap is a warning raised twice, which is the whole fault
        # being fixed here. Cheap (one small atomic write) and only on a change.
        if len(warned) != before:
            try:
                self._save_accumulators()
            except Exception as exc:
                self.logger.debug(f"[VPP] Latch save skipped: {exc}")

    def _ingest_settlement_email(self, sender, subject, body, received_at):
        """Parse one Axle settlement email into the ledger. Returns a note.

        Every outcome is logged. A settlement that quietly fails to land is the
        exact failure the ledger-staleness guard exists to end, so "we could not
        use this message" must never be silent either.
        """
        result = _axle_email.parse_settlement_email(
            sender, subject, body, received_at,
            window_lookup=self._window_for_event_date)
        payload, note = result.get("payload"), result.get("note") or ""
        window = result.get("window")

        if payload is None:
            start = window[0] if window else None
            if not note or "not an Axle settlement email" in note:
                self.logger.debug(f"[VPP] Settlement email ignored - {note}")
            elif start and self._ledger_has_figure_for(start):
                # NOTHING TO DO. The mail scan re-reads every message every six
                # hours by design, so a message we can never parse was warning
                # on every pass - 42 times in the week to 12-Sep-2026 - about the
                # 21-May event, whose authentic figure (0.036 kWh, 4p) Axle's own
                # account had already supplied. "Enter it by hand" was not merely
                # noise, it was wrong: the row was there. Suppressed on the
                # EVIDENCE OF SUCCESS (a settled figure for that window), never on
                # the identity of the message, so a window that later loses its
                # figure starts warning again.
                self.logger.debug(
                    f"[VPP] Settlement email unreadable but already settled - {note}")
            else:
                # Genuinely missing. Say it ONCE per window rather than every
                # scan: the fault is real but static, and an amber line every six
                # hours only teaches the eye to skim them.
                seen = self.store.setdefault("vpp_email_refusal_seen", set())
                key  = start or note
                if key not in seen:
                    seen.add(key)
                    vpp_log(f"[VPP] Settlement email not imported - {note}"
                            + (" - enter it by hand if you want this event recorded."
                               if start else "."), "WARNING")
                else:
                    self.logger.debug(f"[VPP] Settlement email still not importable - {note}")
            return note

        # A window that has just been filed is no longer an outstanding refusal.
        if window and window[0]:
            self.store.setdefault("vpp_email_refusal_seen", set()).discard(window[0])

        try:
            added = self._merge_axle_payload(payload)
        except Exception as exc:
            vpp_log(f"[VPP] Settlement email could not be filed: {exc}", "ERROR")
            return str(exc)

        tx = payload["transactions"][0]
        # _local_time takes a datetime; the row carries an ISO string.
        try:
            when = _local_time(datetime.fromisoformat(tx["start_time"]), "%d/%m %H:%M")
        except (TypeError, ValueError):
            when = str(tx["start_time"])[:16]
        vpp_log(f"[VPP] Settlement email imported - Axle settled "
            f"{abs(tx['flex_kwh']):.2f} kWh at {when} for {POUND}"
            f"{tx['credit_pence'] / 100:.2f}"
            + ("." if added else ", which we already held."))
        return ""

    def actionIngestAxleSettlementEmail(self, action, dev=None):
        """Action: read the newest message off an Email+ IMAP device and file it.

        The message is read from the device's OWN states rather than passed in
        through action props. Cross-plugin prop serialisation drops keys (the
        Email+ sendEmail bug, 09-Apr-2026), and a settlement figure arriving
        blank would be filed as a real one.
        """
        props = getattr(action, "props", {}) or {}
        try:
            dev_id = int(props.get("emailDeviceId") or 0)
        except (TypeError, ValueError):
            dev_id = 0
        if not dev_id or dev_id not in indigo.devices:
            vpp_log("[VPP] Import Axle Settlement Email: no Email+ device chosen. Open the "
                "action and pick the IMAP device carrying the message.", "ERROR")
            return

        email_dev = indigo.devices[dev_id]
        if not email_dev.enabled:
            vpp_log(f"[VPP] Import Axle Settlement Email: '{email_dev.name}' has its "
                f"communication disabled, so its states are frozen at whatever they "
                f"held when it was switched off. Enable it first.", "ERROR")
            return

        st = email_dev.states
        received = datetime.now(timezone.utc)
        raw_date = st.get("messageDate") or ""
        for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%d %b %Y %H:%M:%S %z", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = datetime.strptime(str(raw_date).strip()[:31], fmt)
                received = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
                break
            except (ValueError, TypeError):
                continue

        self._ingest_settlement_email(st.get("messageFrom", ""), st.get("messageSubject", ""),
                                      st.get("messageText", ""), received)

    def _poll_vpp(self):
        """Poll Axle API and advance VPP state machine."""
        if not self.pluginPrefs.get("axleEnabled", False):
            self._stand_down_unstarted_vpp_window("Axle is switched off in Configure")
            return
        if not self.axle:
            self._record_vpp_api_status("No API token configured")
            self._stand_down_unstarted_vpp_window("there is no Axle API token")
            return
        # While the manager is paused the VPP state machine must not advance — pause
        # already stood down any active window and disengaged the inverter, so a
        # pre-charge (force-charge + raised cutoff) or a new window starting here
        # would drive the hardware behind a 'Paused' label. Resume re-detects an
        # in-progress Axle window via the late-detection path.
        if self.store.get("manager_paused", False):
            return

        event = self.axle.get_next_event()   # NETWORK — unlocked (v5.45.0)
        self._record_vpp_api_status(self.axle.last_error)
        with self._state_lock:
            # A FAILED POLL IS NOT A CANCELLATION (review 02-10-2026). The API
            # returns None for "no event" and for a timeout or a 5xx alike; read
            # as "cancelled", one blip before a window undid its floor, dropped to
            # IDLE and slowed polling to every 10 minutes, so the paid window could
            # start up to ten minutes late. A window we already hold is re-applied
            # from what we stored, so its clock still moves it on; only a poll that
            # answered cleanly with nothing cancels it.
            if (event is None and self.axle.last_error
                    and self.store.get("vpp_state") in (VPP_ANNOUNCED, VPP_PRE_CHARGING)
                    and self.store.get("vpp_event")):
                event = self.store["vpp_event"]
            # ...and an event Axle now mark as opted out IS one, even for a window
            # that is already running (audit of batch E).
            if event is None and self._stand_down_opted_out_window():
                return
            self._apply_vpp_event(event)

    def _stand_down_opted_out_window(self):
        """Stop a RUNNING window that Axle now mark as opted out. Caller holds the lock.

        Returns True when it did. An opted-out event comes back from the client as
        "no event", and a running window rides an empty answer out to its stored
        end plus two minutes: right for a blip, wrong here, because Axle do not
        pay for an event that was opted out of, so every minute more is battery
        sold for nothing. The client records which event it saw marked, and only
        for a plain `opted_out: true`; anything else it could not have written
        (None, an odd value, a window that is not the one running) changes
        nothing. The hand-back is the one a normal end uses, so the write to Self
        Consumption is confirmed, retried and kept pending if it does not land,
        and the floors are settled the same way.
        """
        if self.store.get("vpp_state") != VPP_ACTIVE:
            return False
        marked = getattr(self.axle, "last_opted_out", None)
        stored = self.store.get("vpp_event") or {}
        if not isinstance(marked, tuple) or len(marked) != 2 or not isinstance(stored, dict):
            return False
        now = datetime.now(timezone.utc)
        try:
            # The same event: its times overlap the window that is running. Axle
            # can move an event's times, so equality would be too strict.
            same = (marked[0] < stored["end_time"] and marked[1] > stored["start_time"]
                    and marked[0] < marked[1])
            left_min = int(round((stored["end_time"] - now).total_seconds() / 60.0))
        except (KeyError, TypeError, AttributeError):
            return False                       # a time that cannot be read is not a match
        if not same:
            return False
        when = ("at its end" if left_min <= 0 else
                f"{left_min} minute{'s' if left_min != 1 else ''} before its end")
        vpp_log(f"[VPP] Axle now mark the event that is running "
                f"({_clock_words(_to_london(stored['start_time']))} to "
                f"{_clock_words(_to_london(stored['end_time']))}) "
                f"as opted out, so the export is stopped {when} and the inverter is "
                f"handed back. Axle do not pay for an event that was opted out of.",
                level="WARNING")
        self._end_vpp_export(now, stored)
        self._update_vpp_device()
        return True

    def _stand_down_unstarted_vpp_window(self, why):
        """Drop an announced or pre-charging window when Axle can no longer be polled.

        Review 06-12-2026 (finding 49). _poll_vpp returns before the state
        machine when Axle is unticked or its token is gone, so a window that was
        ANNOUNCED or PRE_CHARGING at that moment stayed stored: the manager kept
        about 4 kWh reserved for it, and the flood-prevention sums kept its
        export, until the plugin was restarted. Nothing will ever start that
        window now, so it is stood down the way a cancelled one is. A window
        already ACTIVE is left to its own stored end and the over-run backstop.
        """
        with self._state_lock:
            state = self.store.get("vpp_state", VPP_IDLE)
            if state not in (VPP_ANNOUNCED, VPP_PRE_CHARGING):
                return
            event = self.store.get("vpp_event") or {}
            start = event.get("start_time")
            when  = f" for {_local_time(start)}" if start is not None else ""
            vpp_log(f"[VPP] The Axle event announced{when} is dropped, because {why}. "
                    f"Nothing is held back for it any more.")
            if self.store.get("vpp_cutoff_raised"):
                self._restore_discharge_cutoff()
            self.store["vpp_charge_stopped"] = False
            self._vpp_transition(VPP_IDLE)
            self.store["vpp_active"] = False
            self.store["vpp_event"]  = None
            self._update_vpp_device()

    def _check_vpp_overrun(self):
        """Force-end a VPP window that is running long past its own end time.

        The SECOND, independent guard on the export (v5.62.0). See the call site
        in _evaluate_manager_impl for why one is not enough: the manager re-drives
        ACTION_VPP_EXPORT from the `vpp_active` boolean alone and never consults
        the clock, so every route that stops _poll_vpp reaching its end test leaves
        the export running for ever.

        Deliberately conservative:
          * acts ONLY past our own STORED end + VPP_OVERRUN_GRACE_MINS, so it can
            never truncate a live window — and it uses the stored event for the
            same reason v5.61.1 does, never anything an API just handed back;
          * an unparseable or missing end time does NOTHING (a guess here would be
            worse than the fault it guards);
          * ends through _end_vpp_export, the same path the poll uses, so the
            summary, the JSONL and the state machine all land exactly as normal;
          * logs at WARNING naming the overshoot, because reaching this line at
            all means the primary path failed and that is worth knowing.
        """
        try:
            if self.store.get("vpp_state") != VPP_ACTIVE:
                return
            stored = self.store.get("vpp_event") or {}
            end_time = stored.get("end_time")
            if end_time is None:
                return
            now = datetime.now(timezone.utc)
            deadline = end_time + timedelta(minutes=VPP_OVERRUN_GRACE_MINS)
            if now < deadline:
                return
            overshoot = (now - end_time).total_seconds() / 60.0
            vpp_log(f"[VPP] BACKSTOP - window ended {_local_time(end_time)} but the export "
                f"is still running {overshoot:.0f} min later. The Axle poll has not "
                f"closed it, so the manager is force-ending it now. Check why "
                f"_poll_vpp stopped advancing the state machine.", level="WARNING")
            self._end_vpp_export(now, stored)
        except self.StopThread:
            raise    # plugin shutdown (self.sleep in a Modbus read): not a fault
        except Exception as exc:
            # Never let the backstop break the evaluate it is protecting.
            vpp_log(f"[VPP] Over-run backstop failed: {exc}", level="ERROR")

    def _apply_vpp_event(self, event):
        """Advance the VPP state machine for a fetched event. Caller holds the lock."""
        now           = datetime.now(timezone.utc)
        current_state = self.store["vpp_state"]

        # Direction guard (v5.57.0 — closes the item v5.28.0 recorded as "noted
        # only"). Everything below self-drives an EXPORT: announce, pre-charge,
        # raise the cutoff, then night_export/daytime_export for the window.
        # Axle's API carries an import_export field and has only ever sent
        # "export", but nothing here checked it — an IMPORT event would have
        # been driven as a full export, pushing 4 kW OUT through the very window
        # the grid wants energy IN, draining the battery for a dispatch that
        # settles against us. Treat a non-export event exactly like "no event":
        # the None branch already stands down any pre-window state cleanly, and
        # an ACTIVE window keeps driving to its own stored end (our stored
        # window is always an export one — a non-export event can never reach
        # ACTIVE). Warn ONCE per event (latched on its start time — the poll
        # repeats every 10 minutes, potentially for hours of lead time).
        if event is not None:
            direction = str(event.get("import_export") or "export").strip().lower()
            if direction != "export":
                start_key = str(event.get("start_time"))
                if self.store.get("vpp_direction_warned") != start_key:
                    self.store["vpp_direction_warned"] = start_key
                    vpp_log(f"[VPP] Axle announced a '{direction}' event "
                        f"({_local_time(event['start_time'])}-"
                        f"{_local_time(event['end_time'])}) - this plugin only "
                        f"self-drives EXPORT windows, so it will NOT be driven. "
                        f"If Axle have started sending import events, that needs "
                        f"building, not assuming.", level="WARNING")
                event = None

        if event is None:
            # Axle API returns None when no event is scheduled or the event has ended

            if current_state == VPP_ACTIVE:
                # We self-drive on our OWN stored window — the API returning None
                # usually just means the event ended, but only stop once we are past
                # our stored end_time + 2-min tail, so a transient API blip mid-event
                # cannot cut the export short.
                stored   = self.store.get("vpp_event") or {}
                end_time = stored.get("end_time")
                if end_time is not None and now < end_time + timedelta(minutes=2):
                    self._log_vpp_snapshot(stored)
                    self._update_vpp_device()
                    return
                self._end_vpp_export(now, stored)

            elif current_state != VPP_IDLE:
                # Event cancelled / disappeared before the window opened — stand down.
                vpp_log("[VPP] Event cancelled/disappeared before its window opened - "
                        "standing down")
                self._restore_discharge_cutoff()
                # 5.142.0: no mode write and export_active left alone. Since
                # 5.131.0 nothing before the window drives the inverter, so an
                # export running now belongs to the manager (a flood pre-drain),
                # and stopping it here left its floor flagged with no export.
                self.store["vpp_charge_stopped"] = False
                self._vpp_transition(VPP_IDLE)
                self.store["vpp_active"] = False
                # Every other way to IDLE clears the stored event; this one left it
                # set, so the dashboard kept a countdown to a cancelled window.
                self.store["vpp_event"] = None

            self._update_vpp_device()
            return

        # Event is scheduled
        start_time     = event["start_time"]
        end_time       = event["end_time"]
        hours_to_start = (start_time - now).total_seconds() / 3600.0

        # 5.141.0: BEFORE the window opens, Axle's latest times win. The stored
        # event used to be written once, at announcement, so an event moved
        # earlier exported to its OLD end time, and one moved later was ended
        # early with a false "EVENT COMPLETE". Once ACTIVE the stored window still
        # rules (see the ACTIVE branch below for why).
        if current_state in (VPP_ANNOUNCED, VPP_PRE_CHARGING):
            if self._note_vpp_reschedule(event) and current_state == VPP_PRE_CHARGING \
                    and hours_to_start > 0.5:
                # Moved well later: back to waiting, so pre-charge runs again at
                # the new T-30min and nothing treats the event as imminent.
                self._vpp_transition(VPP_ANNOUNCED)
                current_state = VPP_ANNOUNCED

        if current_state == VPP_IDLE and hours_to_start > 0:
            self.store["vpp_event"] = event
            self.store["vpp_10min_warning_sent"]  = False  # latched per event
            # Discharge cutoff is NOT raised here — it is raised at pre-charge time
            # (30 min before event). Raising it at announcement (up to 24h early)
            # locks the battery below the floor if SOC is low, causing unnecessary
            # grid imports. Solar will always restore SOC before the event; if not,
            # Axle's own firmware will decline to dispatch.
            self._vpp_transition(VPP_ANNOUNCED)
            self._trigger_event("vppAnnounced")
            vpp_log(
                f"[VPP] Event announced: {_local_time(start_time)} - "
                f"{_local_time(end_time)} {_zone_name(end_time)} ({event['duration_hrs']:.1f}h)"
            )
            # Persist every field Axle's API returned to per-event JSONL file
            # under <data_dir>/vpp_events/. Read after the event with eg
            #   jq -c 'select(.type=="announcement")' <file>
            # to inspect the dispatch metadata.
            self._write_vpp_event_header(event)

        elif current_state == VPP_IDLE and hours_to_start <= 0 and now < end_time:
            # Axle published the event late — it's already under way.
            # Skip straight to ACTIVE; Axle's firmware already has control.
            mins_late = int(-hours_to_start * 60)
            vpp_log(
                f"[VPP] Late detection: event already active {_local_time(start_time)} - "
                f"{_local_time(end_time)} {_zone_name(end_time)} (Axle published {mins_late} min late) - "
                f"entering ACTIVE"
            )
            self.store["vpp_event"] = event
            self._anchor_vpp_export()
            # The announced path writes the JSONL header at announcement; this path
            # never announced, so write it here — otherwise the event's snapshot
            # file opens with no announcement record and the post-event analysis
            # loses the dispatch metadata (v5.57.0).
            self._write_vpp_event_header(event)
            # Pre-charge was skipped, so set the discharge cutoff here too — otherwise
            # vpp_cutoff_raised stays False and _verify_ems_registers would reset the
            # cutoff to the health floor mid-window, letting a late-detected NIGHT event
            # over-discharge below the dawn reserve.
            # A running sale that can carry the window needs neither.
            self.store["vpp_flux_carries"] = self._flux_sale_can_carry(event)
            if not self.store["vpp_flux_carries"]:
                self._set_vpp_discharge_cutoff(event, is_daytime=self._event_is_daytime(start_time))
            self._vpp_transition(VPP_ACTIVE, preempted=True)
            self.store["vpp_active"] = True
            self._trigger_event("vppStarted")

        elif current_state == VPP_ANNOUNCED:
            # Single T-10min warning instead of the old minute-by-minute spam.
            # Fires once when we cross 10 min; latched via vpp_10min_warning_sent.
            if hours_to_start <= 10.0 / 60.0 and not self.store.get("vpp_10min_warning_sent"):
                vpp_log(f"[VPP] Event in 10 minutes - Axle handover at T-5min, "
                    f"event window {_local_time(start_time)}-{_local_time(end_time)}")
                self.store["vpp_10min_warning_sent"] = True
            # Existing pre-charge trigger at T-30min (unchanged)
            if hours_to_start <= 0.5:
                self._start_vpp_precharge(event)

        elif current_state == VPP_PRE_CHARGING:
            # 5.131.0: the "stop charging, hold in Self Consumption" step that sat here
            # is gone — pre-charge charges nothing, so it had nothing to stop, and its
            # write fought a running export (21-Sep-2026). The battery is left exactly
            # as the manager or the Flux sale has it until T-2min.

            # Start the self-driven export 2 min BEFORE the window opens, so we are
            # already exporting by the time Axle's meter window begins (v5.28).
            # 5.144.0: unless the window sits wholly inside the peak and the Flux sale
            # is already at the cap, when it simply carries the window. See
            # _flux_sale_can_carry.
            if hours_to_start <= 2.0 / 60.0:
                self._anchor_vpp_export()
                self.store["vpp_charge_stopped"]    = False
                self.store["vpp_flux_carries"]      = self._flux_sale_can_carry(
                    self.store.get("vpp_event") or event)
                self._vpp_transition(VPP_ACTIVE)
                self.store["vpp_active"] = True
                self._trigger_event("vppStarted")
                if self.store["vpp_flux_carries"]:
                    vpp_log("[VPP] T-2min - the Flux sale is already at the export cap, "
                        "so it carries the window and nothing changes on the inverter.")
                else:
                    vpp_log("[VPP] T-2min - self-driving export for the window "
                        "(ignoring Axle dispatch; meter-settled).")

        elif current_state == VPP_ACTIVE:
            # THE END IS JUDGED AGAINST OUR OWN STORED WINDOW, NEVER THE EVENT THE
            # API JUST HANDED BACK. Axle publish the NEXT event within a minute of
            # one finishing, so `event` here can be TOMORROW's window while we are
            # still driving tonight's — and reading its end_time made the stop test
            # `now >= <tomorrow> + 2min`, which is false for a further ~21 hours.
            # Live-hit 11-Aug-2026: tonight's 19:30-20:30 window did not stop at
            # 20:32; at 20:31 the API returned the 12-Aug event and the plugin kept
            # exporting 4 kW from the battery, with a 1% discharge floor and nothing
            # to halt it before the pack was flat. Snapshots went into the NEXT
            # event's file at elapsed -1288 min, which is how it was spotted.
            # The `event is None` branch above has always used the stored window and
            # says why; this branch simply never got the same care.
            stored     = self.store.get("vpp_event") or event
            stored_end = stored.get("end_time") or end_time
            # Snapshot against the stored window too, so the readings land in the
            # running event's file with a sane elapsed figure.
            self._log_vpp_snapshot(stored)
            if now >= stored_end + timedelta(minutes=2):
                # Our timer drives the stop (+2-min tail past the window). We do not
                # wait for Axle to release anything — we never handed it over.
                self._end_vpp_export(now, stored)
                # Review 06-12-2026 (finding 48): the event the API returned may be
                # the NEXT window. It used to wait for the next poll, and an idle
                # poll is ten minutes away, so a window that followed straight on
                # was picked up as much as ten minutes late. Now that this one is
                # closed and the state is IDLE, the returned event is applied on
                # this same poll: a window already under way goes through late
                # detection, and a later one is announced and polled every minute.
                nxt_start = event.get("start_time")
                nxt_end   = event.get("end_time")
                if (self.store.get("vpp_state") == VPP_IDLE
                        and event is not stored
                        and nxt_start is not None and nxt_end is not None
                        and nxt_start != stored.get("start_time")
                        and now < nxt_end):
                    self._apply_vpp_event(event)
                    return

        self._update_vpp_device()

    def _vpp_event_log_path(self, event):
        """Return per-event JSONL file path under <data_dir>/vpp_events/.

        Filename derived from event start_time, e.g. 2026-05-15_0800.jsonl.
        Used both at announcement (to write the event header) and during
        VPP_ACTIVE (to append per-minute snapshots). Designed so the file
        can be read after the event to see exactly what Axle did with the
        inverter — without flooding the Indigo Event Log.
        """
        try:
            start = event.get("start_time")
            if hasattr(start, "strftime"):
                stamp = start.strftime("%Y-%m-%d_%H%M")
            else:
                stamp = str(start).replace(":", "")[:13]
        except Exception:
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
        dir_path = os.path.join(self.data_dir, "vpp_events")
        try:
            os.makedirs(dir_path, exist_ok=True)
        except Exception:
            pass
        return os.path.join(dir_path, f"{stamp}.jsonl")

    def _write_vpp_event_header(self, event):
        """Write the announcement record (every field Axle returned) to the
        per-event JSONL file. Called once when the event transitions to
        VPP_ANNOUNCED."""
        import json as _json
        path = self._vpp_event_log_path(event)
        record = {"type": "announcement",
                  "logged_at": datetime.now(timezone.utc).isoformat()}
        try:
            for k, v in event.items():
                if hasattr(v, "isoformat"):
                    v = v.isoformat()
                try:
                    _json.dumps(v)
                    record[k] = v
                except (TypeError, ValueError):
                    record[k] = str(v)
        except Exception:
            pass
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(_json.dumps(record) + "\n")
            vpp_log(f"[VPP] Event log: {path}")
        except Exception as exc:
            vpp_log(f"[VPP] Could not write event header: {exc}", level="WARNING")

    def _vpp_driver(self, ems_mode):
        """Who is actually driving the inverter, judged from the live register.

        The old field was `"self" if store["export_active"] else "axle"` — it
        mirrored our own intent flag, so it could only ever read "self" once we
        started driving and "axle" before. It never looked at the hardware, and
        therefore could not answer the one question it existed to answer.

        Compare the LIVE mode register against the mode we last wrote instead.
        While we hold Remote EMS nothing else should be able to move it, so a
        mode we did not write means something external did — the signal that
        Axle's cloud dispatch has reached the inverter (or that a stray write
        has). Returns:
          "self"             — register matches the mode we wrote
          "external"         — register holds a mode we did not write
          "self (unverified)" — Modbus read failed, or no mode written yet
          "flux sale"        — the Flux peak sale is carrying the window
          "idle"             — not driving an export right now
        """
        if self._vpp_flux_carries():
            return "flux sale"
        if not self.store.get("export_active"):
            return "idle"
        expected = self.store.get("vpp_export_mode")
        if ems_mode is None or expected is None:
            return "self (unverified)"
        return "self" if ems_mode == expected else "external"

    def _log_vpp_snapshot(self, event):
        """Append one per-minute snapshot of inverter state to the per-event
        JSONL file. Captures everything we'd need to reconstruct what Axle
        did: power flows, EMS mode + limits, SOC. NOT logged to the Indigo
        Event Log — that stays clean.
        """
        import json as _json
        now_ts = time.time()
        if now_ts - self.store.get("vpp_last_snapshot_at", 0) < 55:
            return
        self.store["vpp_last_snapshot_at"] = now_ts

        ems_mode = chg_lim = dis_lim = None
        try:
            inv = self.latest_inverter_data or {}
            ems_mode = self.modbus.read_ems_mode()        if self.modbus and self.modbus.connected else None
            chg_lim  = self.modbus.read_charge_limit()    if self.modbus and self.modbus.connected else None
            dis_lim  = self.modbus.read_discharge_limit() if self.modbus and self.modbus.connected else None

            try:
                start = event["start_time"]
                now_dt = datetime.now(timezone.utc)
                elapsed = (now_dt - start).total_seconds()
            except Exception:
                elapsed = None

            ems_mode_names = {0x00: "PCS Remote Control", 0x01: "Standby",
                              0x02: "Max Self Consumption", 0x03: "Charge Grid First",
                              0x04: "Charge PV First", 0x05: "Discharge PV First",
                              0x06: "Discharge ESS First", 0x07: "Reserved", 0x08: "V2G"}
            record = {
                "type":               "snapshot",
                "logged_at":          datetime.now(timezone.utc).isoformat(),
                "event_elapsed_secs": elapsed,
                "soc_pct":            inv.get("batterySoc"),
                "pv_w":               inv.get("pvPowerWatts"),
                "battery_w":          inv.get("batteryPowerWatts"),
                "home_w":             inv.get("homePowerWatts"),
                "grid_w":             inv.get("gridPowerWatts"),
                "ems_work_mode":      inv.get("emsWorkMode"),
                "ems_mode_register":  ems_mode,
                "ems_mode_name":      ems_mode_names.get(ems_mode) if ems_mode is not None else None,
                "driver":             self._vpp_driver(ems_mode),
                "charge_limit_w":     chg_lim,
                "discharge_limit_w":  dis_lim,
                "grid_status":        inv.get("gridStatus"),
                "battery_temp_c":     inv.get("batteryTempC"),
                "battery_cell_v":     inv.get("batteryCellVoltage"),
                "plant_state":        inv.get("plantRunningState"),
            }
            path = self._vpp_event_log_path(event)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(_json.dumps(record) + "\n")
        except self.StopThread:
            raise    # plugin shutdown (self.sleep in a Modbus read): not a fault
        except Exception:
            pass   # snapshot is best-effort, never raise during active event

        # v5.91.0: ACT on the three registers just read, do not merely file them.
        # Until now this method read the mode, the charge limit and the discharge
        # limit every minute of every window and did nothing but write them to
        # JSONL — so a drift arriving between manager cycles sat in the file,
        # recorded and uncorrected, until verify's next pass. Reusing the values
        # costs no extra Modbus transaction, and the two callers interleave
        # (measured 05-Sep-2026: 20-45s apart), so the effective check rate
        # roughly doubles for free.
        # Separate try: a fault in the check must not cost us the snapshot that
        # was the whole point of the read, and vice versa.
        try:
            self._verify_vpp_export_registers(ems_mode, chg_lim, dis_lim)
        except self.StopThread:
            raise    # plugin shutdown (self.sleep in a Modbus read): not a fault
        except Exception as exc:
            self.logger.debug(f"[VPP] Snapshot-side register check skipped: {exc}")

    def _summarise_vpp_event(self, event):
        """Parse the per-event JSONL file we just closed, compute summary
        stats, write them to the axleVppMonitor device states, and fire a
        Pushover with the headline numbers plus a pre-formed Claude prompt
        the user can paste straight into Claude Code.

        Called once, at the VPP_ACTIVE -> COOLING_OFF transition.  Best-effort:
        never raise — any failure here must not interfere with the cool-off
        state machine.
        """
        import json as _json
        try:
            path = self._vpp_event_log_path(event)
        except Exception:
            path = ""

        # Parse all snapshot records out of the JSONL file
        snapshots   = []
        ended       = None
        foreign     = 0     # snapshots belonging to a different window (see below)
        if path and os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = _json.loads(line)
                        except Exception:
                            continue
                        rtype = rec.get("type")
                        if rtype == "snapshot":
                            # Only snapshots belonging to THIS window (v5.63.0).
                            # A file can hold foreign snapshots: on 11-Aug-2026 an
                            # over-running window wrote 31 of them into the NEXT
                            # event's file at elapsed -1288 min, because the driver
                            # was logging against the event the API had just
                            # returned. v5.61.1 stopped that at source, but the
                            # summariser had no defence of its own and would have
                            # mixed a previous night's readings into the next
                            # event's peak grid export, min PV and mode list — a
                            # confidently wrong report is worse than a missing one.
                            # The bound is deliberately loose: the driver runs
                            # T-2min to end+2min, so anything inside +/-15 min of
                            # the window is legitimate and kept.
                            if _snapshot_in_window(rec, event):
                                snapshots.append(rec)
                            else:
                                foreign += 1
                        elif rtype == "announcement":
                            pass  # announcement records are not surfaced here
                        elif rtype == "event_ended":
                            ended = rec
            except Exception as exc:
                vpp_log(f"[VPP] Could not parse event log {path}: {exc}",
                    level="WARNING")
        if foreign:
            # Never silent: a file holding another window's readings means
            # something upstream filed them wrongly, and that is worth knowing.
            vpp_log(f"[VPP] Ignored {foreign} snapshot(s) in {os.path.basename(path)} "
                f"that fall outside this event's window - they belong to a "
                f"different event and would have skewed the summary.",
                level="WARNING")

        def _to_float(v, default=0.0):
            try:
                return float(v)
            except (TypeError, ValueError):
                return default

        # ----- core summary stats ----------------------------------------
        def _readings(key):
            """The snapshots' real readings of `key`. Review 06-12-2026: a snapshot
            taken before the first good inverter read has None here, and None is
            left out, not counted as 0 W (which gave a false lowest PV and a false
            highest grid reading)."""
            out = []
            for s in snapshots:
                v = s.get(key)
                if isinstance(v, bool):
                    continue
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                if v == v and abs(v) != float("inf"):
                    out.append(v)
            return out

        # None when the run's export was recorded as not known (batch H, point 9).
        _raw_export  = (ended or {}).get("export_kwh", 0.0)
        export_kwh   = None if _raw_export is None else _to_float(_raw_export)
        pv_watts     = _readings("pv_w")
        bat_watts    = _readings("battery_w")
        grid_watts   = _readings("grid_w")
        ems_strings  = [s.get("ems_work_mode")        for s in snapshots
                        if s.get("ems_work_mode")]

        min_pv_w           = int(min(pv_watts))                  if pv_watts   else 0
        max_pv_w           = int(max(pv_watts))                  if pv_watts   else 0
        # battery discharging = negative watts; "max discharge" is most negative magnitude
        max_bat_dis_w      = int(-min(bat_watts))                if bat_watts  else 0
        # grid exporting = negative watts; "peak export" is most negative magnitude
        peak_grid_export_w = int(-min(grid_watts))               if grid_watts else 0

        # Was the driver ever something other than us? Any snapshot reading
        # "external" means the live mode register held a mode we did not write.
        drivers_seen  = {s.get("driver") for s in snapshots if s.get("driver")}
        external_seen = "external" in drivers_seen
        driver_str    = ", ".join(sorted(drivers_seen)) if drivers_seen else "(unknown)"

        # Did our export mode curtail PV?  Mode 0x06 makes the battery do all the
        # discharge and, with the grid held at the DNO cap, the MPPT shuts down —
        # the 15-Jun-2026 fault that mode 0x05 (daytime) exists to avoid.
        #
        # THIS QUESTION ONLY EXISTS IN DAYLIGHT.  The old test was a bare
        # `min_pv_w > 100`, so every dark window reported "PV collapsed" — an
        # alarm about the sun having set.  Live case 05-Aug-2026, a 21:00-22:00
        # BST window: 45 snapshots at 0 W PV, a clean 4.23 kWh export, and a
        # Pushover claiming PV had collapsed.  Gate on the daylight flag latched
        # at VPP_ACTIVE entry, falling back to a fresh solar-window check if the
        # store has been cleared (a restart between event end and summary).
        #
        # AND THE VERDICT READS THE PEAK, NOT THE MINIMUM (v5.66.0).  v5.56.0
        # fixed the fully-dark window; this covers the DAYTIME window whose PV
        # touches zero part-way through.  The first two-hour event (12-Aug-2026,
        # 18:00-20:00 BST) hit it: PV ran at ~1.45 kW, peaked at 1757 W, then
        # collapsed to 0 W from 18:58 and stayed there — so the minimum was 0
        # and a textbook 8.26 kWh window was reported "curtailed".
        #
        # NOT SUNSET, AND NOT US.  Sunset that day was 20:47:47 — 48 min AFTER
        # the window closed, 1h50m after PV hit zero.  The sun was well up
        # throughout; a partial solar eclipse and cloud took the irradiance
        # (a 551 W -> 1757 W recovery inside five minutes is cloud, not an
        # astronomical curve).  Curtailment was IMPOSSIBLE anyway: in 0x05 with
        # charge pinned at 0, PV can only be curtailed above house + export cap
        # (~4.99 kW that evening) and it peaked at 1.76 kW.
        #
        # So a zero MINIMUM says nothing — PV can reach zero mid-window for
        # eclipse, cloud, or simply a window that outlasts the daylight later in
        # the year.  Only a peak that never lifts means the MPPT was shut down.
        daytime = self.store.get("vpp_is_daytime")
        if daytime is None:
            try:
                daytime = self._event_is_daytime(event.get("start_time"))
            except Exception:
                daytime = False
        daytime = bool(daytime)

        # AND A DAYLIGHT WINDOW AT THE EDGE OF THE SOLAR DAY EXPECTS NOTHING
        # ANYWAY (v5.73.0). The daytime gate brackets by dawn and dusk, so the
        # last forty minutes before sunset count as daytime - and a 14.25 kWp
        # array at five degrees of elevation makes essentially nothing, so a
        # zero peak there is the sun, not a shut-down MPPT.
        # Live-hit on the 16-Aug-2026 window (20:00-21:00 BST, sunset 20:40):
        # PV read 0 W across all 48 snapshots and the report said "curtailed",
        # while the forecast for that hour was 153 W falling to zero. It had
        # predicted the zero. Curtailment was IMPOSSIBLE too - in 0x05 with
        # charge pinned at 0 it needs PV above house + export cap, about 5 kW.
        # So the verdict now asks what was EXPECTED. A negligible forecast
        # excuses a zero; a substantial one still condemns it, which is the
        # 15-Jun-2026 failure this check exists for (a mid-morning window whose
        # forecast ran to kilowatts while mode 0x06 held the MPPT down).
        # An UNKNOWN forecast changes nothing - it must not quietly excuse a
        # real fault, so the older, noisier verdict stands in that case.
        expected_pv_w = self._forecast_pv_peak_w(event)

        if not daytime:
            pv_status = "n/a (dark window)"
        elif pv_watts and max_pv_w > 100:
            pv_status = "ran"
        elif expected_pv_w is not None and expected_pv_w < PV_EXPECTED_MIN_W:
            pv_status = "n/a (no PV expected)"
        else:
            pv_status = "curtailed"

        # The boolean is the "nothing went wrong with PV" flag a trigger wants,
        # so a dark window is True — there was no PV to lose.  pv_status carries
        # the detail that a boolean cannot.
        pv_survived = pv_status != "curtailed"

        # rough PV produced over the window: avg watts * hours
        try:
            duration_hrs = float(event.get("duration_hrs", 0.0))
        except Exception:
            duration_hrs = 0.0
        if pv_watts:
            avg_pv_w = sum(pv_watts) / len(pv_watts)
            pv_kwh   = (avg_pv_w * duration_hrs) / 1000.0
        else:
            pv_kwh = 0.0

        ems_modes_seen = sorted({m for m in ems_strings if m})
        ems_modes_str  = ", ".join(ems_modes_seen) if ems_modes_seen else "(unknown)"

        # ----- write summary to axleVppMonitor states --------------------
        # The lastVpp* states are one event's record, written whole or not at all
        # (audit of batch H, 06-12-2026). lastVppExportKwh is a number state and
        # cannot hold "not known", so batch H left it alone for an event with no
        # export figure, while lastVppDate moved on: the date of this event beside
        # the kWh of the one before. openmeteo_battery_optimiser.py reads the two
        # as a pair and takes that kWh off today's export when the date is today.
        # So an event with no export figure changes none of these states: they
        # stay, all of them, on the last event whose figures are known. This
        # event is in the ledger, the log and the notice below, with no figure.
        try:
            dev = self._find_device("axleVppMonitor")
            if dev and export_kwh is None:
                vpp_log("[VPP] The last-event summary on the Axle VPP device still shows "
                        "the event before this one. This event's export is not known, "
                        "and the device's export figure cannot say so, so none of the "
                        "summary was changed. This event is in the ledger and in this "
                        "log.")
            elif dev:
                event_date = ""
                try:
                    st = event.get("start_time")
                    if hasattr(st, "strftime"):
                        event_date = _local_time(st, "%Y-%m-%d %H:%M")
                    else:
                        event_date = str(st)
                except Exception:
                    pass
                dev.updateStatesOnServer([
                    {"key": "lastVppDate",                 "value": event_date},
                    {"key": "lastVppExportKwh",            "value": round(export_kwh, 2)},
                    {"key": "lastVppPvKwh",                "value": round(pv_kwh,     2)},
                    {"key": "lastVppMinPvW",               "value": min_pv_w},
                    {"key": "lastVppMaxPvW",               "value": max_pv_w},
                    {"key": "lastVppMaxBatteryDischargeW", "value": max_bat_dis_w},
                    {"key": "lastVppPeakGridExportW",      "value": peak_grid_export_w},
                    {"key": "lastVppPvSurvived",           "value": pv_survived},
                    {"key": "lastVppPvStatus",             "value": pv_status},
                    {"key": "lastVppEmsModes",             "value": ems_modes_str},
                    {"key": "lastVppDriver",               "value": driver_str},
                    {"key": "lastVppLogPath",              "value": path or ""},
                ])
        except Exception as exc:
            vpp_log(f"[VPP] Could not update axleVppMonitor summary states: {exc}",
                level="WARNING")

        # Add our own figures for this window to the ledger — BOTH of them.
        # `export_kwh` is the counter delta across the whole driven run,
        # lead-in and trail included; the integrated figure covers only the
        # paid window. They differ by a couple of minutes of tails normally,
        # and by three quarters of an hour when a window fails to stop (11-Aug
        # read 7.05 kWh for an hour whose cap allows 4). Only the second is
        # comparable with what Axle settles.
        window_kwh = None
        try:
            # The RAW values: the integrator leaves out a sample it cannot read.
            # _to_float made a missing grid reading 0 W, which it then integrated
            # as a real moment of no export (review 06-12-2026).
            window_kwh = _vpp_ledger.integrate_window_kwh(
                [(s.get("event_elapsed_secs"), s.get("grid_w")) for s in snapshots],
                event.get("duration_hrs"))
        except Exception as exc:
            vpp_log(f"[VPP] Could not integrate in-window export: {exc}", level="WARNING")

        self._record_vpp_ledger_event(event, export_kwh,
                                      driver=driver_str, log_path=path or "",
                                      window_kwh=window_kwh)

        # ----- Pushover: headline numbers + pre-formed Claude prompt -----
        # The prompt used to ask what AXLE did — wording left over from the
        # observe-and-hand-over model that v5.28.0 replaced with self-drive in
        # June. We drive every window ourselves now and ignore Axle's dispatch,
        # so those questions had a false premise baked in and sent the reader
        # looking for behaviour that was never going to be in the file.
        window_str = "daytime" if daytime else "dark"
        # THE HEADLINE IS THE PAID HOUR, NOT THE WHOLE RUN (v5.91.0).
        # export_kwh is the counter delta across everything we drove, and the
        # driver deliberately runs two minutes either side of the window, so it
        # overstates what Axle settles by ~0.23 kWh on a textbook event. It was
        # the title, the first body line AND the event-log one-liner, so all
        # three read about 6% high while window_kwh -- the figure that is
        # actually comparable, computed a few lines above and already stored in
        # the ledger -- appeared nowhere the reader would see it.
        # Axle's own settlements settle the argument: over the seven events they
        # have settled, window_kwh is 0.17 kWh from their number and export_kwh
        # is 0.82 kWh from it (measured 05-Sep-2026).
        rate_per_kwh = _as_float(self.pluginPrefs.get("axleVppRatePerKwh"), 1.00)
        outside_kwh  = ((export_kwh - window_kwh)
                        if window_kwh is not None and export_kwh is not None else None)

        # 5.145.1: figures as a person writes them ("4 kWh", not "4.00 kWh"),
        # the money with the pound sign, and no brackets used as markers.
        sold_str = (f"{_plain_number(window_kwh)} kWh"
                    if window_kwh is not None else "")
        run_str  = (f"{_plain_number(export_kwh)} kWh" if export_kwh is not None else "")
        if window_kwh is not None:
            title = f"VPP window done - {sold_str} sold"
            essential = [
                f"We sold {sold_str} inside the paid hour, worth about "
                f"{POUND}{window_kwh * rate_per_kwh:.2f} at "
                f"{_plain_number(rate_per_kwh * 100, 1)}p a unit.",
            ]
            # Only worth a sentence when there is something to explain. Below a
            # tenth of a unit the tails are rounding, and saying so every time
            # would train the reader to skip the line that matters when a window
            # genuinely over-runs.
            if outside_kwh is not None and outside_kwh >= 0.1:
                essential.append(
                    f"We sent out {run_str} altogether. The extra "
                    f"{_plain_number(outside_kwh)} kWh went either side of the "
                    f"window, so it earns the ordinary export rate, not the "
                    f"event rate."
                )
        elif export_kwh is None:
            # Neither figure could be measured (batch H, point 9). Say so; a
            # "0 kWh exported" here would be believed.
            title = "VPP window done - amount not known"
            essential = [
                "The window ran, but how much was sent out could not be measured "
                "this time: the inverter's export counter had no reading to "
                "measure from. Axle's own figure will follow when they settle.",
            ]
        else:
            # Never present the run total as though it were the settled figure.
            title = f"VPP window done - {run_str} exported"
            essential = [
                f"We sent out {run_str} while driving the export. The "
                f"paid-hour figure could not be measured this time, so treat that "
                f"as the whole run and not as what Axle will settle.",
            ]

        # A window that something else was driving is not a detail -- it is the
        # headline. Essential, so it can never be one of the lines shed to fit.
        if external_seen:
            essential.append("Warning: something outside the plugin moved the "
                             "inverter mode during the window.")
        # Panels held back in daylight is the 15-Jun-2026 fault this check
        # exists for, so it is essential too. As an optional line it was shed
        # whenever the real file path (about 160 characters) was in the body.
        # Short, and no claim about the forecast, which may be unknown.
        if pv_status == "curtailed":
            essential.append(f"The panels made only {_plain_number(pv_kwh, 1)} kWh "
                             f"in daylight and may have been held back.")

        # Diagnostics. Every one of these is in the JSONL as well, which is what
        # makes them the right lines to drop when the body will not fit.
        optional = []
        # The solar line is only news when there was sun to have. A dark window,
        # or one where none was forecast, used to print "Solar: 0.00 kWh (n/a
        # (dark window)), peaking at 0 W." (5.145.1).
        if pv_status == "ran":
            optional.append(f"The panels made about {_plain_number(pv_kwh, 1)} kWh "
                            f"in the window, peaking at {max_pv_w} W.")
        optional += [
            f"The battery peaked at {max_bat_dis_w} W going out and the grid at "
            f"{peak_grid_export_w} W.",
            f"Through the {window_str} window the inverter ran in "
            f"{_modes_words(ems_modes_seen)}, driven by {_driver_words(drivers_seen)}.",
        ]
        tail = [
            "",
            "-- Ask Claude --",
            "Read the latest VPP JSONL file at",
            f"  {path}",
            "This was a SELF-DRIVEN export (we hold Remote EMS over Modbus and",
            "ignore Axle's dispatch; Axle settles on the meter). Tell me:",
            f"  1. Did we hold the export target for the full window ({window_str})?",
            "  2. What EMS mode + register values did we use, and were they",
            "     the right ones for the conditions?",
            "  3. Did anything external move the mode register mid-window?",
            "  4. Any recommended changes to _drive_vpp_export /",
            "     _verify_ems_registers.",
        ]
        body = _fit_pushover_body(essential, optional, tail)
        try:
            self._send_pushover(title, body, priority="0")
        except Exception as exc:
            vpp_log(f"[VPP] Pushover summary send failed: {exc}", level="WARNING")

        # Also log the headline to the Indigo Event Log so the user has a
        # single grep-able line for each event.  No JSONL spam, just the
        # one-liner.
        _run_words = ("the whole run's export is not known" if export_kwh is None
                      else f"{export_kwh:.2f} kWh over the whole run")
        _paid_str = (f"{window_kwh:.2f} kWh sold in the paid hour ({_run_words})"
                     if window_kwh is not None
                     else "the amount exported is not known (neither the run nor the "
                          "paid hour could be measured)" if export_kwh is None
                     else f"{export_kwh:.2f} kWh exported (paid hour not measured)")
        vpp_log(f"[VPP] Summary: {_paid_str}, "
            f"PV {pv_kwh:.2f} kWh ({pv_status}), "
            f"peak grid export {peak_grid_export_w} W, "
            f"{window_str} window, driver {driver_str}, "
            f"EMS modes: {ems_modes_str}. Log: {path}")
        if external_seen:
            vpp_log("[VPP] External control was detected during the window - the mode "
                "register held a value the plugin did not write. Check the JSONL "
                "snapshots for when it changed.", level="WARNING")

    def _note_vpp_reschedule(self, event):
        """Adopt Axle's new times for an event that has not started (5.141.0).

        Returns True when the stored event was replaced. Called only in ANNOUNCED
        and PRE_CHARGING; an ACTIVE window is never moved by the API.
        """
        stored = self.store.get("vpp_event") or {}
        old_start, old_end = stored.get("start_time"), stored.get("end_time")
        new_start, new_end = event.get("start_time"), event.get("end_time")
        if new_start is None or new_end is None or new_end <= new_start:
            return False
        if old_start == new_start and old_end == new_end:
            return False
        self.store["vpp_event"] = event
        if old_start != new_start:
            self.store["vpp_10min_warning_sent"] = False   # latched per start time
        old_txt = (f"{_local_time(old_start)}-{_local_time(old_end)}"
                   if old_start is not None and old_end is not None else "unknown")
        vpp_log(f"[VPP] Event rescheduled by Axle: was {old_txt}, now "
                f"{_local_time(new_start)}-{_local_time(new_end)}")
        try:
            self._save_accumulators()      # the restart-safe copy carries the new window
        except Exception as exc:
            vpp_log(f"[VPP] Saving the rescheduled window failed: {exc}", level="WARNING")
        return True

    def _start_vpp_precharge(self, event):
        """Assess SOC 30 min before VPP event; read-only since 5.131.0, no grid import.

        The discharge cutoff is raised here (not at announcement) so it only
        applies close to the event — avoiding unnecessary battery lockout hours
        in advance. If SOC is below the required level, we do NOT import from
        grid: solar will have charged the battery throughout the day, and if
        energy is still short, Axle's own firmware will decline to dispatch
        rather than us importing at cost to cover their export.
        """
        duration_hrs    = event.get("duration_hrs", 1.0)
        cap_kwh         = _as_float(self.pluginPrefs.get("batteryCapacityKwh"), BATTERY_CAPACITY_KWH)
        if cap_kwh <= 0:
            cap_kwh = BATTERY_CAPACITY_KWH   # guard the (required_kwh / cap_kwh) divisions below
        max_export_kw   = _max_export_kw(self)
        dawn_target_pct = self._dawn_target_pct()

        # For daytime events solar will recharge during/after the event, so we
        # only need to hold the export energy itself.  For night events we must
        # also hold the dawn reserve so the battery survives until morning.
        is_daytime  = self._event_is_daytime(event.get("start_time"))
        export_kwh  = max_export_kw * duration_hrs / VPP_DISCHARGE_EFFICIENCY
        if is_daytime:
            required_kwh = export_kwh
            required_soc = min(100.0, (required_kwh / cap_kwh) * 100.0)
            dawn_kwh     = 0.0
        else:
            dawn_kwh     = cap_kwh * dawn_target_pct / 100.0
            required_kwh = export_kwh + dawn_kwh
            required_soc = min(100.0, (required_kwh / cap_kwh) * 100.0)
            required_soc = max(required_soc, dawn_target_pct)

        if self._flux_armed():
            # Match the floor that will actually be installed below. In this
            # path the event is still ANNOUNCED; it may spend its own allocation.
            floor_pct = max(dawn_target_pct if not is_daytime else 0.0,
                            self._policy_discharge_floor_pct(dispatch_event=event))
            dawn_kwh = cap_kwh * floor_pct / 100.0
            required_kwh = export_kwh + dawn_kwh
            required_soc = min(100.0, required_kwh / cap_kwh * 100.0)

        # Current battery level. Review 06-12-2026: None when it is not known. The
        # inverter data is empty from a plugin start until the first good read, and
        # `.get("batterySoc", 0.0)` read that as an empty battery: a false "battery
        # low" warning and Pushover for a window the battery could cover.
        try:
            current_soc = float((self.latest_inverter_data or {}).get("batterySoc"))
        except (TypeError, ValueError):
            current_soc = None
        current_kwh  = None if current_soc is None else cap_kwh * current_soc / 100.0

        self.store["vpp_pre_charge_soc"] = required_soc

        # 5.131.0: NOTHING IS WRITTEN 30 MINUTES AHEAD ANY MORE. Pre-charge has not
        # charged since the plugin stopped importing for events, and the two writes
        # it still made were leftovers: the event floor, which is now set when the
        # window takes over at T-2min in every case (as 5.127.1 already did under a
        # running Flux sale), and a switch to Self Consumption once the battery was
        # "ready", which only ever got in the way (21-Sep-2026 it wrote over a
        # Saving Session export). CliveS, 1-Oct-2026: "do it". What stays is this
        # read-only check and its heads-up; the energy itself is planned hours
        # earlier by the event cover (flux_strategy.event_cover, 5.124.0).
        self.store["vpp_floor_deferred"] = True
        if self._flux_sale_running():
            log("[Flux] An Axle window starts at "
                f"{_local_time(event.get('start_time'))}. The peak sale already keeps "
                "its energy back, so the sale carries on until the window takes over.")

        if current_kwh is None:
            vpp_log("[VPP] The battery level is not known yet (the inverter has not "
                    "been read since the plugin started), so whether it holds enough "
                    "for this window was not checked. The window is driven all the same.")
        elif current_kwh >= required_kwh:
            if self._flux_armed():
                vpp_log(f"[VPP] SOC sufficient ({current_soc:.0f}%) for "
                        f"{export_kwh:.1f} kWh export plus {dawn_kwh:.1f} kWh "
                        f"protected reserve and later commitments")
            elif is_daytime:
                vpp_log(
                    f"[VPP] SOC sufficient ({current_soc:.0f}%, {current_kwh:.1f} kWh) for "
                    f"{duration_hrs:.1f}h export ({export_kwh:.1f} kWh) - daytime, solar will recharge"
                )
            else:
                vpp_log(
                    f"[VPP] SOC sufficient ({current_soc:.0f}%, {current_kwh:.1f} kWh) for "
                    f"{duration_hrs:.1f}h export ({export_kwh:.1f} kWh) + dawn reserve "
                    f"({dawn_kwh:.1f} kWh)"
                )
        else:
            shortfall = required_kwh - current_kwh
            vpp_log(
                f"[VPP] SOC low ({current_soc:.0f}%, shortfall {shortfall:.1f} kWh) - "
                f"proceeding without grid import; Axle will assess at dispatch time",
                level="WARNING",
            )
            self._alert_vpp_shortfall(
                event, current_soc, current_kwh, required_kwh, shortfall, is_daytime
            )

        self._vpp_transition(VPP_PRE_CHARGING, preempted=True)

    def _alert_vpp_shortfall(self, event, current_soc, current_kwh,
                             required_kwh, shortfall, is_daytime):
        """Pushover a heads-up when pre-charge finds the battery short for the window.

        Until v5.58.0 a shortfall produced ONE log line and nothing else, so the
        first anyone knew of an under-delivered window was the settlement figure
        days later. That mattered little while events arrived with 18-24 h of
        notice and a manual opt-in; it matters now that Axle opt us in by default
        (08-Aug-2026) and short-notice events give as little as 2 h, leaving far
        less room for solar to top the battery up before the window opens.

        Deliberately priority 0, so quiet hours CAN suppress it: there is nothing
        to be done about it at 03:00 — pre-charge never imports by design (see
        _start_vpp_precharge) — and being woken to be told the export will be
        smaller helps nobody. The log line above is the durable record.

        Wrapped whole: this is an advisory on the pre-charge path, and a failure
        to describe the shortfall must never stop the window being driven.
        """
        try:
            # Review 06-12-2026 (finding 47): whole sentences, no em-dashes and
            # no "SOC"; the title says which window, the body what short means.
            title, body = _vpp_shortfall_alert_text(
                event, current_soc, current_kwh, required_kwh, shortfall,
                is_daytime, self._flux_armed(), datetime.now(timezone.utc))
            self._send_pushover(title, body, priority="0")
        except Exception as exc:
            vpp_log(f"[VPP] shortfall alert failed: {exc}", level="ERROR")

    def _set_vpp_discharge_cutoff(self, event, is_daytime=False):
        """Set discharge cutoff at pre-charge time (30 min before event).

        Daytime events (solar forecast available during/after event):
          Use the health floor (1%) — the battery can discharge freely because
          solar will recharge it during the day.  No need to hold a dawn reserve.

        Night events (before dawn or after dusk, no solar recharge coming):
          Use the dawn target (15%) — ensures the battery can survive overnight
          until the next morning's solar even after the event has dispatched.

        Called from _start_vpp_precharge() with the is_daytime flag already
        determined, NOT at announcement time.
        """
        self._flux_preempt("Axle pre-charge cutoff")
        floor_pct, reason = self._vpp_floor_pct(is_daytime)

        if self.modbus:
            self.modbus.set_discharge_cutoff(floor_pct)
            if self._owns_backup_reserve():
                self._set_backup_reserve(
                    self._policy_discharge_floor_pct(dispatch_event=event))
            self.store["vpp_cutoff_raised"] = True   # prevents verify() fighting the VPP floor
            vpp_log(f"[VPP] Discharge cutoff set to {floor_pct:.0f}% ({reason})")

    def _vpp_floor_pct(self, is_daytime):
        """The 40048 floor an Axle window holds, and why (split out in 5.141.0 so
        the restart re-assert in _verify_ems_registers writes the same figure)."""
        health_floor    = _as_float(self.pluginPrefs.get("batteryHealthCutoff"), 1.0)
        dawn_target_pct = self._dawn_target_pct()

        if is_daytime:
            floor_pct = health_floor
            reason    = "daytime event - solar will recharge"
        else:
            floor_pct = dawn_target_pct
            reason    = "night event - protecting dawn floor"

        # Never below the absolute cutoff. The Flux reserve and every OTHER
        # commitment go on the backup reserve instead, computed with this event
        # excluded so the dispatch can spend its own allocation.
        return max(floor_pct, health_floor, self._absolute_cutoff_pct()), reason

    def _forecast_pv_peak_w(self, event):
        """Peak forecast watts over an event's window, or None if unknown.

        Wraps the pure `_forecast_peak_w_for_window` with this plugin's
        forecast store and the local-time conversion. Wrapped whole: an
        advisory figure must never cost the summary that carries the export.
        """
        try:
            def _iso_dt(v):
                if v is None:
                    return None
                if isinstance(v, datetime):
                    dt = v
                else:
                    try:
                        dt = datetime.fromisoformat(str(v))
                    except (TypeError, ValueError):
                        return None
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

            start = _iso_dt(event.get("start_time")) if event else None
            end   = _iso_dt(event.get("end_time"))   if event else None
            if start is None:
                return None
            start_local = _to_london(start)
            end_local   = _to_london(end) if end else start_local

            fcast = self.latest_forecast_data or {}
            peak  = None
            for key in ("_hourly_p50_today", "_hourly_p50_tomorrow"):
                got = _forecast_peak_w_for_window(fcast.get(key) or {},
                                                  start_local, end_local)
                if got is not None:
                    peak = got if peak is None else max(peak, got)
            return peak
        except Exception:
            return None

    def _restore_discharge_cutoff(self):
        """Restore discharge cutoff to the health floor after VPP."""
        if self.modbus:
            floor = self._write_policy_floors()
            self.store["vpp_cutoff_raised"] = False   # allow verify() to manage cutoff again
            vpp_log(f"[VPP] Discharge cutoff restored to {floor:.0f}% (policy floor)")

    def _anchor_vpp_export(self):
        """Note the day's export figure as a window starts: what it is measured from.

        Batch H, point 9: None when that figure has had no reading since midnight.
        Its 0.0 in the store is then a place-holder, and a window anchored on it
        would be credited with everything exported since midnight the moment the
        real figure arrived. With no anchor the window's export is reported as
        not known; what Axle settles is not affected.
        """
        anchor = self._day_kwh("grid_export_daily_kwh")
        self.store["vpp_export_start_kwh"] = anchor
        if anchor is None:
            vpp_log("[VPP] The inverter's export counter has had no reading since "
                    "midnight, so there is nothing to measure this window's export "
                    "from. The amount exported will be reported as not known. What "
                    "Axle settles is not affected.", level="WARNING")

    def _vpp_export_so_far(self):
        """kWh exported since the window's anchor, or None when that is not known:
        no anchor, or no reading of the day's export figure (batch H, point 9)."""
        anchor  = self.store.get("vpp_export_start_kwh")
        current = self._day_kwh("grid_export_daily_kwh")
        if anchor is None or current is None:
            return None
        try:
            return current - float(anchor)
        except (TypeError, ValueError):
            return None

    def _end_vpp_export(self, now, event):
        """Stop the self-driven VPP export at window end (+2-min tail).

        Restores Self Consumption + the health-floor discharge cutoff and returns
        the state machine straight to IDLE — no COOLING_OFF / Axle-release wait,
        because we never handed control to Axle. Records the wrap-up + summary.
        """
        event = event or {}
        # None when it is not known (batch H, point 9): see _vpp_export_so_far.
        vpp_export = self._vpp_export_so_far()
        self.store["vpp_last_export_kwh"] = (None if vpp_export is None
                                             else round(vpp_export, 2))

        # Hand the inverter back, and CONFIRM it landed. set_self_consumption()
        # returns False when the write was rejected, clamped, or the socket was
        # already dead — and until v5.64 that answer was thrown away, so the state
        # machine went IDLE claiming the export had stopped while the inverter was
        # still sitting in 0x05/0x06 selling the battery. The only backstop was
        # _verify_ems_registers, which runs on the 60-SECOND manager cycle (this
        # comment said "~15 MINUTE" until v5.91.0 — MANAGER_EVAL_INTERVAL is 60,
        # and 55 runs were counted in the 05-Sep-2026 window), so a
        # failed hand-back drained up to ~0.08 kWh to the grid outside the paid
        # window — unpaid, silent (one generic Modbus ERROR line, nothing
        # VPP-tagged), and straight against the self-sufficiency KPI.
        #
        # 5.144.0: a window the Flux sale carried wrote nothing, so it has nothing
        # to hand back and no floor to restore. Either write would stop the sale.
        carried  = self._vpp_flux_carries()
        released = carried
        if not carried and self.modbus and self.modbus.connected:
            released = bool(self.modbus.set_self_consumption())
            if not released:
                # One immediate retry: the commonest cause is a dropped socket,
                # and the failed write already flags the connection for reconnect.
                # 5.142.0: so reconnect FIRST. Writes refuse while the link is
                # marked down, so the retry used to fail at once and the paid
                # export ran on until the next poll had reconnected.
                if not self.modbus.connected:
                    self.modbus.connect(timeout=self.SHUTDOWN_CONNECT_TIMEOUT_S,
                                        retries=0, ignore_backoff=True)
                if self.modbus.connected:
                    released = bool(self.modbus.set_self_consumption())
        if not released:
            vpp_log("[VPP] Hand-back to Self Consumption NOT confirmed at window end - "
                "the inverter may still be exporting. Re-asserting every tick until "
                "it lands.", level="WARNING")
        self.store["vpp_handback_pending"] = not released
        if not carried:
            self._restore_discharge_cutoff()

        was_exporting = bool(self.store.get("export_active"))
        self.store["export_active"]        = False
        self.store["vpp_active"]           = False
        self.store["vpp_export_submode"]   = None
        self.store["vpp_bank_charge_cap_w"] = -1
        # The transition persists accumulators: include completion in that snapshot.
        self.store["had_vpp_today"] = True
        self._vpp_transition(VPP_IDLE)
        self.store["vpp_event"]     = None
        if released and not carried:
            self._flux_window_ended()
        self._trigger_event("vppEnded")
        # The export this window started has stopped too (finding 87). A window
        # the Flux sale carried started no export of its own, so it stops none.
        _note_export_stopped(self, was_exporting)

        # Wrap-up record in the per-event JSONL file (best-effort)
        try:
            import json as _json
            path = self._vpp_event_log_path(event)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(_json.dumps({
                    "type":       "event_ended",
                    "logged_at":  now.isoformat(),
                    "export_kwh": None if vpp_export is None else round(vpp_export, 3),
                    "carried_by_flux": carried,
                }) + "\n")
        except Exception:
            pass

        amount = ("an amount that is not known, because the inverter's export counter "
                  "had no reading to measure it from" if vpp_export is None
                  else f"~{vpp_export:.2f} kWh")
        if carried:
            vpp_log(f"[VPP] >>> EVENT COMPLETE <<<  the Flux sale exported "
                f"{amount} and runs on.")
        else:
            vpp_log(f"[VPP] >>> EVENT COMPLETE <<<  self-driven export {amount}. "
                f"Restored to Self Consumption.")

        # Post-event summary -> axleVppMonitor states + Pushover (best-effort)
        try:
            self._summarise_vpp_event(event)
        except Exception as _exc:
            vpp_log(f"[VPP] Summary step failed: {_exc}", level="WARNING")

    def _vpp_transition(self, new_state, preempted=False):
        """Transition VPP state machine to a new state."""
        old_state = self.store["vpp_state"]
        floor_deferred = bool(self.store.get("vpp_floor_deferred"))
        # Flux lets go BEFORE the state machine's own writes, not after: a paid
        # window taking the inverter must not find a Flux claim still standing,
        # and a release discovered a tick later would restore the baseline over
        # the top of the window's mode.
        # ANNOUNCED is not a driving state — it writes nothing, and _flux_other_owner
        # deliberately does not treat it as an owner, because the cheap window is
        # where the energy for the dispatch gets bought. Pre-empting here would
        # stand Flux down at announcement and undo that fix from the other side.
        # A window the sale is carrying (5.144.0) takes nothing from Flux at all.
        if new_state != VPP_ACTIVE:
            self.store["vpp_flux_carries"] = False
        self.store["vpp_carry_short_since"] = 0.0
        carried = new_state == VPP_ACTIVE and self._vpp_flux_carries(new_state)
        if (not preempted and not carried and new_state not in (VPP_IDLE, VPP_ANNOUNCED)
                and old_state != new_state):
            self._flux_preempt(f"an Axle VPP window ({new_state})")
        self.store["vpp_state"] = new_state
        if new_state != VPP_PRE_CHARGING:
            self.store["vpp_floor_deferred"] = False
        if self.debug:
            vpp_log(f"[VPP] State: {old_state} -> {new_state}")

        # Any engagement cancels a pending hand-back retry — re-asserting the
        # 0x02 baseline during a live window would kill a paid export (v5.64).
        if new_state != VPP_IDLE:
            self.store["vpp_handback_pending"] = False

        # On entry to VPP_ACTIVE we self-drive the export (v5.28). Axle settle on
        # the meter reading so exporting it ourselves counts identically — and
        # their cloud dispatch proved unreliable (no-show 10-Jun-2026; Axle
        # acknowledged a SigEnergy-API fault that may not be fixed before the next
        # event). _drive_vpp_export() does the actual driving here for a prompt
        # start at T-2min, and the manager's ACTION_VPP_EXPORT override re-runs it
        # each tick. The discharge floor (next-day reserve) was set at pre-charge,
        # or, when pre-charge left it to a running Flux sale, is set just below —
        # after the pre-emption above, so the Flux release cannot overwrite it.
        if new_state == VPP_ACTIVE:
            self._vpp_end_solar_overflow()

            # Latch whether this is a daylight window (set once at entry). The live
            # sub-mode (bank-surplus vs discharge) is then re-decided every tick by
            # _drive_vpp_export from real PV/home; vpp_export_mode tracks the actual
            # mode register (0x02/0x05/0x06) for the verify loop.
            event = self.store.get("vpp_event") or {}
            self.store["vpp_is_daytime"]       = self._event_is_daytime(event.get("start_time"))
            self.store["vpp_export_submode"]   = None    # force a mode log on first drive
            self.store["vpp_bank_charge_cap_w"] = -1
            if carried:
                vpp_log("[VPP] >>> VPP WINDOW ACTIVE <<<  carried by the Flux sale, "
                    "already exporting at the cap.")
            else:
                if floor_deferred and old_state == VPP_PRE_CHARGING:
                    self._set_vpp_discharge_cutoff(event, self.store["vpp_is_daytime"])
                vpp_log("[VPP] >>> VPP WINDOW ACTIVE <<<  self-driving export "
                    f"({'daytime' if self.store['vpp_is_daytime'] else 'dark'} window, "
                    "DNO-capped; Axle dispatch ignored).")
                self._drive_vpp_export()

        # Persist the new state immediately (crash-safe, atomic) so a restart or
        # crash mid-window resumes without relying on the Axle API still
        # returning the active event. accumulators.json is the authoritative
        # cross-restart store (pluginPrefs only flush on a graceful shutdown).
        self._save_accumulators()

    def _vpp_end_solar_overflow(self):
        """A paid window replaces Solar Overflow."""
        if self.store.get("solar_overflow_active"):
            self.store["solar_overflow_active"]       = False
            self.store["solar_overflow_charge_cap_w"] = 0
            # Same dwell as an ordinary release: a daylight VPP window ending
            # should not hand straight back to a marginal overflow decision.
            self.store["solar_overflow_released_at"]  = datetime.now(timezone.utc)

    def _rehydrate_vpp_state(self):
        """Resume an in-progress Axle VPP window after a plugin restart.

        The VPP state machine is otherwise re-driven purely from the Axle API on
        each poll, so a restart mid-window relies on Axle still returning the
        active event. If its endpoint drops the event once the window is live,
        the rest of the window would be silently missed — Predbat issue #3051's
        failure mode. The window is persisted to accumulators.json on every
        transition and restored into the store by _load_accumulators; here, with
        modbus available, we make the time-based decision.

        Best-effort — never blocks startup.
        """
        state = self.store.get("vpp_state", VPP_IDLE)
        event = self.store.get("vpp_event")
        now   = datetime.now(timezone.utc)
        decision = _vpp_resume_decision(state, event, now)

        if decision == "idle":
            return

        if decision == "ended":
            # Window finished while the plugin was down. The discharge-cutoff
            # register may still be raised in hardware (it survives a plugin
            # restart) — reset it to the health floor and drop back to Self
            # Consumption so the manager evaluates cleanly.
            vpp_log(f"[VPP] Persisted window ended during downtime "
                f"(ended {_local_time(event.get('end_time'))}) - cleaning up")
            try:
                if self.modbus:
                    self.modbus.set_self_consumption()
                self._restore_discharge_cutoff()
            except Exception as exc:
                vpp_log(f"[VPP] Restart cleanup failed: {exc}", level="WARNING")
            was_exporting = bool(self.store.get("export_active"))
            self.store["vpp_event"]         = None
            self.store["vpp_active"]        = False
            self.store["export_active"]     = False
            self.store["vpp_cutoff_raised"] = False
            self._vpp_transition(VPP_IDLE)   # re-persists, clearing the window
            _note_export_stopped(self, was_exporting)
            return

        # decision == "resume" — the window is still open. Restore the state
        # machine only; NO hardware re-issue here. For an ACTIVE window the
        # manager's ACTION_VPP_EXPORT override re-drives the export on its next
        # tick. Keeping vpp_cutoff_raised set stops _verify_ems_registers lowering
        # the floor. 5.141.0: the register no longer survives a clean stop
        # (shutdown releases it), so the first connected verify pass writes the
        # window's floor again — raised_floor_unconfirmed.
        self.store["vpp_active"] = (state == VPP_ACTIVE)
        if self.store.get("vpp_cutoff_raised"):
            self.store["raised_floor_unconfirmed"] = True
        vpp_log(f"[VPP] Resuming persisted '{state}' window after restart - "
            f"{_local_time(event.get('start_time'))}-{_local_time(event.get('end_time'))} "
            f"(Axle API not required; cutoff-raised="
            f"{self.store.get('vpp_cutoff_raised', False)})")

    def _export_daylight_view(self, now_utc=None):
        """ "sun", "dark" or "assumed": what _export_is_daylight answers, and why.

        "assumed" is the unknown case (no forecast, one that does not describe
        today, half a solar day, or a check that failed). It is driven as daylight,
        at any hour, for the reason set out in _export_is_daylight: panels first
        with no sun does what battery first does. But it is not SEEN daylight, and
        a log line must not say the sun is up at 1am because a forecast is two days
        old (review 06-12-2026, batch C audit). The driver reads this for its
        words only; the mode it picks is _export_is_daylight's, unchanged.
        """
        fcast = self.latest_forecast_data or {}
        if not fcast.get("_dawn_times") and not fcast.get("_hourly_p50_today"):
            return "assumed"   # no forecast to reason from: assume sun, the cheap error
        try:
            now = now_utc or datetime.now(timezone.utc)
            # Review 06-12-2026: a forecast that HAS data but does not describe
            # today is unknown too, and _event_is_daytime answers "night" for it.
            # That is right for its other callers and wrong here (see above).
            day   = _to_london(now).strftime("%Y-%m-%d")
            slots = [watts
                     for key in ("_hourly_p50_today", "_hourly_p50_tomorrow")
                     for slot, watts in (fcast.get(key) or {}).items()
                     if str(slot).startswith(day)]
            dawn     = (fcast.get("_dawn_times") or {}).get(day)
            has_dusk = any(isinstance(w, (int, float)) and w > 0 for w in slots)
            if dawn is not None and has_dusk:
                # A whole solar day.
                return "sun" if self._event_is_daytime(now) else "dark"
            if dawn is not None or not slots:
                # Half a day (a dawn and no dusk), or a forecast more than a day
                # old that says nothing about today: unknown, so daylight.
                return "assumed"
            # The forecast covers today and no hour reaches generating level: a
            # real answer (a very dull day), so dark, unless the panels themselves
            # say otherwise. A reading that is absent overrules nothing.
            try:
                pv_w = float((getattr(self, "latest_inverter_data", None) or {})
                             .get("pvPowerWatts"))
            except (TypeError, ValueError):
                pv_w = None
            return ("sun" if pv_w is not None and pv_w > self.EXPORT_DAYLIGHT_PV_W
                    else "dark")
        except Exception as exc:
            self.logger.debug(f"[VPP] Daylight check failed ({exc}) - assuming daylight")
            return "assumed"

    def _drive_vpp_export(self, now_utc=None):
        """Self-drive the export, re-evaluated each manager tick while a window runs.

        Pre-empts Flux first. A Saving Session reaches here with vpp_state still
        IDLE, so the state-machine hook alone would not cover it.

        Driven by BOTH the VPP state machine (ACTION_VPP_EXPORT) and an Octopus
        Saving Session (ACTION_SAVING_SESSION) — the name is historical.

        Two sub-modes, chosen from live PV vs the export target:

        - "bank"  (daytime, PV surplus >= target): stay in Max Self Consumption
          (mode 0x02) and CAP the battery charge to (surplus - target). The
          inverter then exports the target to the grid (held at the DNO cap) and
          banks only the PV above the target — full paid export AND the battery
          charges, with no PV curtailment. This is the same mechanism as Solar
          Overflow (proven on hardware 15-Jun-2026: PV 5.75 kW -> home 0.61 +
          export 4.00 + battery charge 1.13).

        - "discharge" (dark window, or PV surplus < target): issue a discharge
          command so the battery tops the export up to the target — daytime uses
          mode 0x05 (PV-first) with charge pinned to 0; dark uses 0x06 (ESS-first).

        Hysteresis (HYST_W) around the crossover stops the mode flapping when PV
        hovers at the target. Modbus is only written on a sub-mode change or when
        the bank charge cap shifts beyond a deadband, so re-running every tick is
        cheap. The grid export is held at the DNO cap by the inverter's
        commissioned export limit in every sub-mode.
        """
        self._flux_preempt("a driven export window")
        if not self.modbus:
            return

        first      = not self.store.get("export_active")
        inv_max_w  = int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000)
        target_w   = int(_max_export_kw(self) * 1000)
        daytime    = self._export_is_daylight(now_utc)

        def assumed():
            """Daylight driven on an unknown, not seen: for the words only."""
            return daytime and self._export_daylight_view(now_utc) == "assumed"

        inv       = self.latest_inverter_data or {}
        pv_w      = int(inv.get("pvPowerWatts", 0))
        home_w    = int(inv.get("homePowerWatts", 0))
        surplus_w = max(0, pv_w - home_w)

        # Guarantee the full export: the instant surplus < target, use discharge so
        # the battery tops the grid up to the target (bank mode / self-consumption
        # will NOT discharge to export, so it would fall short). Only ENTER bank when
        # surplus is comfortably above target (>= target + HYST) — that one-sided
        # margin stops a brief PV spike flapping us into 0x02. Once banking, hold it
        # down to target (in the [target, target+HYST) band bank still exports the
        # full target, just banks a little less), then drop to discharge below target.
        HYST_W   = 400
        prev_sub = self.store.get("vpp_export_submode")
        if not daytime:
            sub = "discharge"
        elif surplus_w < target_w:
            sub = "discharge"
        elif surplus_w >= target_w + HYST_W:
            sub = "bank"
        else:
            sub = prev_sub or "discharge"   # band [target, target+HYST): hold prev

        # 5.142.0: every write is CHECKED, and the sub-mode, mode and cap are
        # recorded only once they have landed. They used to be recorded (and
        # "export started" fired) whatever the inverter said, and the next tick
        # then saw prev_sub == sub and wrote nothing, so a failed first write was
        # never retried here. A failure now clears the sub-mode so the next tick
        # re-drives from scratch.
        if not self.modbus.connected:
            self.store["vpp_export_submode"] = None
            return
        ok = True
        if sub == "bank":
            charge_cap_w = max(0, surplus_w - target_w)
            if prev_sub != "bank":
                # Switch into Max Self Consumption (resets limits to inv_max), then
                # apply the charge cap below. vpp_export_mode tracks 0x02 for verify.
                ok = bool(self.modbus.set_self_consumption())
                if ok:
                    self.store["vpp_export_mode"]       = 0x02
                    self.store["vpp_bank_charge_cap_w"] = -1   # force the cap write below
                    vpp_log(f"[VPP] Bank-surplus export - PV {pv_w}W, home {home_w}W, surplus "
                        f"{surplus_w}W >= target {target_w}W: mode 0x02, charge cap "
                        f"{charge_cap_w}W (export {target_w}W from PV, bank the rest).")
            prev_cap = self.store.get("vpp_bank_charge_cap_w", -1)
            if ok and abs(prev_cap - charge_cap_w) > 300:
                if self.modbus.set_charge_limit(charge_cap_w, quiet=True):
                    self.store["vpp_bank_charge_cap_w"] = charge_cap_w
                else:
                    ok = False
        else:
            if prev_sub != "discharge":
                if daytime:
                    ok = bool(self.modbus.daytime_export(inv_max_w))   # mode 0x05 + charge 0
                    mode = 0x05
                else:
                    ok = bool(self.modbus.night_export(inv_max_w))     # mode 0x06
                    mode = 0x06
                if ok:
                    self.store["vpp_export_mode"]       = mode
                    self.store["vpp_bank_charge_cap_w"] = -1
                    vpp_log(f"[VPP] Discharge export - PV {pv_w}W, home {home_w}W, surplus "
                        f"{surplus_w}W < target {target_w}W: mode "
                        f"{'0x05 PV-first' if daytime else '0x06 ESS-first'}, battery tops "
                        f"the export up to {target_w}W."
                        + (" The solar forecast does not cover today, so whether it is "
                           "light is not known and panels first is used to be safe: "
                           "with no sun it does what battery first does."
                           if assumed() else ""))
            elif daytime and self.store.get("vpp_export_mode") == 0x06:
                # Review 06-12-2026: the mode used to be chosen only on ENTRY to this
                # sub-mode, so a window that began in the dark and ran past dawn
                # stayed battery-first, which holds the panels at zero. One way
                # only: panels-first with no sun behaves as battery-first, so there
                # is nothing to change back at dusk, and nothing to flap.
                ok = bool(self.modbus.daytime_export(inv_max_w))       # mode 0x05 + charge 0
                if ok:
                    self.store["vpp_export_mode"]       = 0x05
                    self.store["vpp_bank_charge_cap_w"] = -1
                    if assumed():
                        vpp_log("[VPP] The solar forecast does not cover today, so "
                                "whether it is light is not known. The export changes "
                                "from battery first to panels first (mode 0x05) to be "
                                "safe: with no sun the two do the same, and with sun "
                                "the panels are not held back. The battery still tops "
                                f"the export up to {target_w} W.")
                    else:
                        vpp_log("[VPP] The sun is up, so the export changes from battery "
                                "first to panels first (mode 0x05). The panels are no "
                                "longer held back, and the battery still tops the export "
                                f"up to {target_w} W.")

        if not ok:
            self.store["vpp_export_submode"] = None
            vpp_log(f"[VPP] The {sub} export write was NOT confirmed by the inverter - "
                    f"retrying on the next tick", level="WARNING")
            return
        self.store["vpp_export_submode"] = sub
        if first:
            self.store["export_active"] = True
            self._trigger_event("exportStarted")

    def _vpp_event_str(self):
        """The announced window as "19:00-20:00", or "" when there is none.

        Consumers append this to a sentence ("VPP event announced: …"), so an
        empty string must read as "nothing to add" rather than "unknown" — the
        callers already guard on falsiness. A window on another day is prefixed
        with its date; today's stays short, because that is the common case and
        the whole point is a glanceable line on a phone.

        Times go through _local_time so they match the device states and the
        log, all of which are Europe/London — the stored event is UTC-aware and
        printing that raw would read an hour early through BST.
        """
        event = self.store.get("vpp_event") or {}
        start = event.get("start_time")
        end   = event.get("end_time")
        if not start or not end:
            return ""
        try:
            window = f"{_local_time(start)}-{_local_time(end)}"
            return window if _local_time(start, "%Y-%m-%d") == _local_today_str() \
                else f"{_local_time(start, '%d/%m')} {window}"
        except Exception:
            # A malformed stored event must not take the whole status payload
            # down — every caller treats "" as "say nothing".
            return ""

    # ================================================================
    # VPP earnings ledger
    # ================================================================
    #
    # What we EXPORTED and what Axle PAID are different numbers, and only the
    # second one is earnings. Axle settles on `flex_kwh` — the change against a
    # baseline — so a window our own snapshots record as 4.23 kWh settles at
    # 3.838. The ledger holds both, side by side, and never averages them into
    # a single figure that means neither.
    #
    # Axle's rows arrive through ONE importer (`importAxleLedger`) reading a
    # drop file. Today that file is written by hand from the account page;
    # a cookie-authenticated fetch or a widened API token would write the same
    # file, and nothing downstream would need to change.

    def _vpp_ledger_path(self):
        return _vpp_ledger.ledger_path(self.data_dir)

    def _vpp_ledger_summary(self):
        """The ledger view, re-read when the file changes or the hour does.

        Three dashboard pages poll /api/status, so this is on a hot path. The
        cache is keyed on mtime, so an import shows up immediately, and on the
        clock hour, so the figures counted from now keep moving.
        """
        path = self._vpp_ledger_path()
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0.0
        # Review 06-12-2026 (finding 55): keyed on the clock hour as well as the
        # file. The summary carries ages counted from now (how long the oldest
        # unpaid event has waited, how old the last import is) and the month to
        # date. Keyed on the file alone they froze until something wrote it, so
        # with nothing arriving the seven-day alarms could never be reached and
        # the tile kept last month's figure: the dead feed read healthy.
        hour   = int(time.time() // 3600)
        cached = getattr(self, "_vpp_ledger_cache", None)
        if cached and len(cached) >= 3 and cached[0] == mtime and cached[2] == hour:
            return cached[1]
        try:
            summary = _vpp_ledger.summarise(_vpp_ledger.load_ledger(path))
        except Exception as exc:
            # A broken ledger must not take the status endpoint down with it,
            # and must not read as "no earnings" either.
            vpp_log(f"[VPP] Ledger summary failed: {exc}", level="WARNING")
            summary = {"load_error": f"{type(exc).__name__}: {exc}"}
        self._vpp_ledger_cache = (mtime, summary, hour)
        return summary

    def _record_vpp_ledger_event(self, event, export_kwh, driver="", log_path="",
                                 window_kwh=None):
        """Add what we observed for one finished event to the ledger.

        Keyed on the window, so re-running the summariser corrects the row
        rather than counting the event twice.
        """
        try:
            start = (event or {}).get("start_time")
            end   = (event or {}).get("end_time")
            if not start:
                return
            path   = self._vpp_ledger_path()
            rate   = _as_float(self.pluginPrefs.get("axleVppRatePerKwh"), 1.00)
            ledger = _vpp_ledger.load_ledger(path)
            if ledger.get("load_error"):
                # The same refusal _merge_axle_payload makes (review 02-10-2026):
                # saving here replaced every settled Axle row with this one event.
                vpp_log(f"[VPP] Ledger not updated: {os.path.basename(path)} did not "
                        f"parse ({ledger['load_error']}). It has been left as it is; "
                        f"this event is still in the VPP log.", level="WARNING")
                return
            _vpp_ledger.record_local_event(ledger, start, end, export_kwh, rate,
                                           driver=driver, log_path=log_path,
                                           window_kwh=window_kwh)
            _vpp_ledger.save_ledger(path, ledger)
            self._vpp_ledger_cache = None
            _figure = ("no export figure of our own"
                       if export_kwh is None and window_kwh is None
                       else f"{round(float(window_kwh), 2)} kWh inside the paid hour"
                       if export_kwh is None
                       else f"{round(float(export_kwh), 2)} kWh")
            vpp_log(f"[VPP] Ledger: recorded {_figure} for "
                f"{_local_time(start, '%d/%m %H:%M')} (our figure - Axle settles later)")
        except Exception as exc:
            vpp_log(f"[VPP] Could not record event in ledger: {exc}", level="WARNING")

    def importAxleLedger(self, valuesDict=None, typeId=None):
        """Menu: merge <data_dir>/vpp_axle_import.json into the ledger.

        A drop file rather than a paste box, because the payload is a few
        kilobytes of JSON and an Indigo textfield is the wrong shape for it.
        The file is the seam: anything that can write it can feed the ledger.

        Take the whole `routes/account/index` loader object from the Axle
        account page, or just its `balance`, `transactions` and `events` keys —
        both are accepted.
        """
        if log_startup_banner:
            log_startup_banner(self.pluginId, self.pluginDisplayName, self.pluginVersion)

        drop = os.path.join(self.data_dir, "vpp_axle_import.json")
        if not os.path.exists(drop):
            vpp_log(f"[VPP] No import file found. Save the Axle account JSON to:\n"
                f"      {drop}\n"
                f"      then run this menu item again.", level="WARNING")
            return

        try:
            with open(drop, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except Exception as exc:
            vpp_log(f"[VPP] Import file could not be read: {exc}", level="ERROR")
            return

        # Accept the whole loader object as well as the trimmed form — pulling
        # three keys out by hand is exactly where a paste goes wrong.
        if "transactions" not in payload and isinstance(payload.get("data"), dict):
            payload = payload["data"]

        try:
            added = self._merge_axle_payload(payload)
        except Exception as exc:
            vpp_log(f"[VPP] Import failed: {exc}", level="ERROR")
            return

        summary = self._vpp_ledger_summary()
        life    = summary.get("lifetime_gbp")
        life_s  = f"\u00a3{life:.2f}" if life is not None else "unknown"
        vpp_log(f"[VPP] Ledger import complete - {added} new transaction(s). "
            f"Lifetime {life_s}, "
            f"{summary.get('events_settled', 0)} settled, "
            f"{summary.get('events_pending', 0)} pending.")

        # Rename rather than delete: if the merge was wrong, the source is
        # still on disk to look at.
        try:
            os.replace(drop, drop + ".imported")
        except OSError:
            pass
        self._update_vpp_device()

    def _vpp_earnings_brief(self):
        """The few ledger figures small enough to ride along with /api/status.

        Deliberately not the event list — that is what /api/vpp is for. Keys
        are None rather than 0 when unknown, and consumers must render them as
        such.
        """
        s = self._vpp_ledger_summary()
        return {
            "lifetime_gbp":      s.get("lifetime_gbp"),
            "available_gbp":     s.get("available_gbp"),
            "month_to_date_gbp": s.get("month_to_date_gbp"),
            "events_gbp":        (s.get("by_kind") or {}).get("events_gbp"),
            "events_pending":    s.get("events_pending"),
            "can_withdraw":      s.get("can_withdraw"),
            "age_days":          s.get("axle_age_days"),
            # Non-None when Axle's stored headline is older than the rows
            # beneath it - see vpp_ledger.summarise.
            "balance_behind_gbp": s.get("balance_behind_gbp"),
        }

    def get_dashboard_vpp(self):
        """The /api/vpp payload: the ledger plus whatever is coming next."""
        summary = dict(self._vpp_ledger_summary())
        summary["next_event"] = self._vpp_next_event_info()
        summary["state"]      = self.store.get("vpp_state", "idle")
        summary["active"]     = self.store.get("vpp_active", False)
        summary["rate_per_kwh"] = _as_float(self.pluginPrefs.get("axleVppRatePerKwh"), 1.00)
        return summary

    def _vpp_next_event_info(self):
        """The announced window in machine-readable form, or None.

        `_vpp_event_str` gives a phrase to append to a sentence; this gives the
        parts, so a page can render a countdown without parsing English. None
        means "nothing announced", which is a real answer and not an error —
        read it alongside `apiStatus`, because a dead feed also has nothing to
        announce.
        """
        event = self.store.get("vpp_event") or {}
        start = event.get("start_time")
        end   = event.get("end_time")
        if not start or not end:
            return None
        try:
            now = datetime.now(timezone.utc)
            duration_hrs = event.get("duration_hrs") or 0.0
            max_export_kw = _max_export_kw(self)
            rate = _as_float(self.pluginPrefs.get("axleVppRatePerKwh"), 1.00)
            return {
                "start_utc":    start.isoformat() if hasattr(start, "isoformat") else str(start),
                "end_utc":      end.isoformat() if hasattr(end, "isoformat") else str(end),
                "start_local":  _local_time(start, "%d %b %H:%M"),
                "end_local":    _local_time(end, "%H:%M"),
                "duration_hrs": round(duration_hrs, 2),
                "seconds_until_start": int((start - now).total_seconds()),
                "seconds_until_end":   int((end - now).total_seconds()),
                "import_export": event.get("import_export", "export"),
                # An ESTIMATE at the DNO cap, not a promise. Axle's own forecast
                # is used when it sends one.
                "estimate_gbp": round(max_export_kw * duration_hrs * rate, 2),
                "axle_forecast_kwh": event.get("forecast_dispatch_kwh"),
                "axle_estimate_gbp": (round(event["estimated_revenue_p"] / 100.0, 2)
                                      if event.get("estimated_revenue_p") is not None else None),
            }
        except Exception as exc:
            vpp_log(f"[VPP] Could not build next-event info: {exc}", level="WARNING")
            return None

    def _update_vpp_device(self, dev=None):
        """Push VPP state to the axleVppMonitor device (`dev` when one is given)."""
        if dev is None:
            dev = self._find_device("axleVppMonitor")
        if not dev:
            return

        event         = self.store.get("vpp_event") or {}
        start_str     = ""
        end_str       = ""
        duration_hrs  = 0.0

        if event.get("start_time"):
            start_str    = _local_time(event["start_time"], "%H:%M %d/%m")
            end_str      = _local_time(event["end_time"])
            duration_hrs = event.get("duration_hrs", 0.0)

        max_export_kw = _max_export_kw(self)
        vpp_rate      = _as_float(self.pluginPrefs.get("axleVppRatePerKwh"), 1.00)  # GBP/kWh, configurable (default £1)
        earnings_est  = round(max_export_kw * duration_hrs * vpp_rate, 2)

        # Feed health. Without this the device reads a calm "Standby" whether the
        # API is healthy and quiet or rejecting every call (see _record_vpp_api_status).
        api_error = self.store.get("vpp_api_error")
        last_ok   = self.store.get("vpp_api_last_ok")
        last_ok_s = datetime.fromtimestamp(last_ok).strftime("%H:%M %d/%m") if last_ok else "never"

        states = [
            {"key": "apiStatus",         "value": api_error or "OK"},
            {"key": "apiLastOk",         "value": last_ok_s},
            {"key": "vppStatus",         "value": "Active" if self.store["vpp_active"] else "Standby"},
            {"key": "vppState",          "value": self.store["vpp_state"]},
            {"key": "eventStartTime",    "value": start_str},
            {"key": "eventEndTime",      "value": end_str},
            {"key": "preChargeRequired", "value": str(self.store["vpp_pre_charge_soc"])},
            {"key": "estimatedEarnings", "value": str(earnings_est)},
            # Empty, not "0.0", when the last window's export is not known.
            {"key": "vppLastExportKwh",  "value": ("" if self.store.get("vpp_last_export_kwh") is None
                                                   else str(round(self.store.get("vpp_last_export_kwh"), 2)))},
            {"key": "lastUpdate",        "value": datetime.now().strftime("%H:%M:%S")},
        ]

        # Settled earnings, from the ledger. These are Axle's numbers, not
        # ours. A figure Axle has not published yet reads "pending" — never
        # 0.00, which on a control page is indistinguishable from "you earned
        # nothing" and would be wrong for several days after every event.
        try:
            summary  = self._vpp_ledger_summary()
            life     = summary.get("lifetime_gbp")
            avail    = summary.get("available_gbp")
            month    = summary.get("month_to_date_gbp")
            by_kind  = summary.get("by_kind") or {}
            pending  = summary.get("events_pending")
            states += [
                {"key": "lifetimeEarnings",  "value": "unknown" if life  is None else f"{life:.2f}"},
                {"key": "availableBalance",  "value": "unknown" if avail is None else f"{avail:.2f}"},
                {"key": "monthToDate",       "value": "pending" if month is None else f"{month:.2f}"},
                {"key": "eventEarningsTotal","value": f"{by_kind.get('events_gbp', 0.0):.2f}"},
                {"key": "eventsSettled",     "value": int(summary.get("events_settled", 0) or 0)},
                {"key": "eventsPending",     "value": int(pending or 0)},
                {"key": "ledgerUpdated",     "value": summary.get("axle_fetched_local") or "never"},
                # The age and the health beside the date. A bare "imported 19/08"
                # reads as calmly as "imported this morning" on a control page,
                # which is how 17 days went unremarked.
                {"key": "ledgerAgeDays",     "value": (int(round(summary["axle_age_days"]))
                                                       if summary.get("axle_age_days") is not None else -1)},
                {"key": "ledgerStatus",      "value": (self.store.get("vpp_ledger_stale")
                                                       or "being fed")},
            ]
        except Exception as exc:
            vpp_log(f"[VPP] Could not add ledger states: {exc}", level="WARNING")

        dev.updateStatesOnServer(states)

    def _vpp_precharge_shares_flux(self):
        """True while an Axle pre-charge has left the inverter to the Flux sale.

        5.131.0: pre-charge always defers now, so this is True for the whole of
        pre-charge — it writes nothing and owns nothing until T-2min.

        Set once, when pre-charge starts, and cleared when the VPP leaves
        pre-charge. Deliberately not re-derived each tick: if the sale sells out
        and hands back, the pre-charge still has nothing to write, and the
        floors still wait for the window.
        """
        return (self.store.get("vpp_state", VPP_IDLE) == VPP_PRE_CHARGING
                and bool(self.store.get("vpp_floor_deferred")))

    def _vpp_flux_carries(self, state=None):
        """True while the Flux peak sale is exporting an Axle window for it."""
        return ((state or self.store.get("vpp_state", VPP_IDLE)) == VPP_ACTIVE
                and bool(self.store.get("vpp_flux_carries")))

    def _vpp_shares_flux(self):
        """True while the VPP state machine leaves the inverter to Flux."""
        return self._vpp_precharge_shares_flux() or self._vpp_flux_carries()

    def _vpp_event_inside_peak(self, event):
        """True when an event starts and ends inside one 16:00-19:00 peak."""
        start = (event or {}).get("start_time")
        end   = (event or {}).get("end_time")
        if _flux_strategy is None or start is None or end is None:
            return False
        try:
            tz = _london_tz()
            return (_flux_strategy.in_window(start, tz, _flux_strategy.FLUX_PEAK_START,
                                             _flux_strategy.FLUX_PEAK_END)
                    and end <= _flux_strategy.next_local(start, tz,
                                                         _flux_strategy.FLUX_PEAK_END))
        except Exception:                                    # noqa: BLE001
            return False

    def _vpp_watch_carried_window(self):
        """Every tick: a paid window never depends on the sale going on. Self-locking.

        The sale can sell out, stand aside for a storm or be pre-empted. If it has
        not been at the cap for VPP_CARRY_GRACE_S, the driver takes over as it would
        have at T-2min. The manager decides on this same tick, so its own gates
        (a power-cut lockout, say) still have the last word on exporting. With the
        inverter link down nothing can be done, and a stale reading proves nothing.
        """
        with self._state_lock:
            try:
                if not self._vpp_flux_carries():
                    return
                event = self.store.get("vpp_event") or {}
                end   = event.get("end_time")
                if end is None or datetime.now(timezone.utc) >= end:
                    return                       # nothing left to earn but the tail
                if not (self.modbus and self.modbus.connected):
                    return
                if self._flux_sale_at_the_cap():
                    self.store["vpp_carry_short_since"] = 0.0
                    return
                now_ts = time.time()
                since  = float(self.store.get("vpp_carry_short_since") or 0.0)
                if not since:
                    self.store["vpp_carry_short_since"] = now_ts
                    return
                if now_ts - since < VPP_CARRY_GRACE_S:
                    return
                vpp_log("[VPP] The Flux sale stopped carrying the window, so the "
                    "export driver is taking it over.", level="WARNING")
                self.store["vpp_flux_carries"]      = False
                self.store["vpp_carry_short_since"] = 0.0
                self._vpp_end_solar_overflow()
                self._set_vpp_discharge_cutoff(event, bool(self.store.get("vpp_is_daytime")))
                self.store["last_manager"] = 0.0
                self._save_accumulators()
            except self.StopThread:
                raise    # plugin shutdown (self.sleep in a Modbus read): not a fault
            except Exception as exc:                         # noqa: BLE001
                vpp_log(f"[VPP] Carried window watch failed: {exc}", level="ERROR")

    def actionForceVppExportTest(self, action):
        """Action: exercise the live VPP export driver (auto bank vs discharge) for testing.

        Forces a daytime VPP context and runs _drive_vpp_export() once against the
        current live PV/home, so the inverter picks the same sub-mode it would in a
        real daytime event: bank-surplus (mode 0x02 + charge cap) when PV exceeds the
        export target, or discharge (0x05) when it doesn't. Pause the manager first to
        hold it; restore with Set Self-Consumption then Resume Battery Manager.
        """
        with self._state_lock:
            self._flux_preempt("a Force VPP Export Drive action")
            self.store["vpp_is_daytime"]        = True
            self.store["vpp_export_submode"]    = None
            self.store["vpp_bank_charge_cap_w"] = -1
            log("[Action] Force VPP export drive (test) - daytime context; live PV "
                "decides bank vs discharge")
            self._drive_vpp_export()

    def menuShowVppStatus(self):
        """Menu: Log current VPP state and next event details."""
        state   = self.store.get("vpp_state", "idle")
        active  = self.store.get("vpp_active", False)
        event   = self.store.get("vpp_event") or {}
        vpp_log(f"[VPP] State={state} Active={'YES' if active else 'no'}")
        if event:
            start = event.get("start_time")
            end   = event.get("end_time")
            start_s = _local_time(start, "%H:%M %d/%m") if start else "?"
            end_s   = _local_time(end)                  if end   else "?"
            vpp_log(f"[VPP] Next event: {start_s} - {end_s} BST "
                f"({event.get('duration_hrs', 0):.1f}h) "
                f"precharge={self.store.get('vpp_pre_charge_soc', 0):.0f}%")
        else:
            vpp_log("[VPP] No event scheduled")
        if not self.axle:
            vpp_log("[VPP] Axle API not configured", level="WARNING")
        return True

    def menuShowVppExport(self):
        """Menu: Log VPP export summary for today."""
        axle_enabled = self.pluginPrefs.get("axleEnabled", False)
        state        = self.store.get("vpp_state", "idle")
        active       = self.store.get("vpp_active", False)
        last_export  = self.store.get("vpp_last_export_kwh")
        had_vpp      = self.store.get("had_vpp_today", False) or active

        vpp_log("[VPP] ============ VPP Export Summary ============")
        vpp_log(f"[VPP] Axle enabled:        {'YES' if axle_enabled else 'NO'}")
        vpp_log(f"[VPP] Axle token:          {'configured' if self.axle else 'not set'}")
        vpp_log(f"[VPP] Current state:       {state}")
        vpp_log(f"[VPP] Event active:        {'YES - Axle in control' if active else 'No'}")

        if active:
            ongoing = self._vpp_export_so_far()
            vpp_log("[VPP] Export so far:       "
                    + ("not known yet" if ongoing is None else f"{ongoing:.2f} kWh")
                    + "  (event in progress)")
        elif had_vpp:
            vpp_log("[VPP] Last event export:   "
                    + ("not known" if last_export is None else f"{last_export:.2f} kWh"))
        else:
            vpp_log("[VPP] Last event export:   No VPP event recorded today")

        dev = self._find_device("axleVppMonitor")
        if dev:
            start = dev.states.get("eventStartTime", "")
            end   = dev.states.get("eventEndTime", "")
            earn  = dev.states.get("estimatedEarnings", "")
            chg   = dev.states.get("preChargeRequired", "0")
            if start:
                vpp_log(f"[VPP] Event window:        {start} - {end}")
                vpp_log(f"[VPP] Est. earnings:       {POUND}{earn}")
                if float(chg) > 0:
                    vpp_log(f"[VPP] Pre-charge target:   {chg}% SOC")
                else:
                    vpp_log("[VPP] Pre-charge:          Not needed (SOC sufficient)")

        vpp_log("[VPP] =============================================")
        return True

    def menuShowVppEarnings(self):
        """Menu: print the earnings ledger — what Axle has settled, beside ours.

        Deliberately shows BOTH kWh columns. They differ by about 0.4 kWh on a
        clean event, because Axle settles on the change against a baseline
        rather than on raw export, and seeing the pair is the only way to tell
        an ordinary baseline deduction from a window that genuinely went wrong
        (11-Aug over-ran and shows a 3.2 kWh gap).
        """
        s = self._vpp_ledger_summary()

        if s.get("load_error"):
            vpp_log(f"[VPP] Ledger could not be read: {s['load_error']}", level="ERROR")
            return True

        def money(v, unknown="unknown"):
            return unknown if v is None else f"{POUND}{v:.2f}"

        by_kind = s.get("by_kind") or {}
        vpp_log("[VPP] ============ EARNINGS LEDGER ============")
        vpp_log(f"[VPP] Lifetime earnings:   {money(s.get('lifetime_gbp'))}")
        vpp_log(f"[VPP] Available to draw:   {money(s.get('available_gbp'))}"
            f"{'  (withdrawable now)' if s.get('can_withdraw') else ''}")
        vpp_log(f"[VPP] This month:          {money(s.get('month_to_date_gbp'), 'nothing settled yet')}")
        vpp_log("[VPP] ---- where the money came from ----")
        vpp_log(f"[VPP]   Grid events:       {POUND}{by_kind.get('events_gbp', 0.0):.2f}")
        vpp_log(f"[VPP]   Monthly top-ups:   {POUND}{by_kind.get('top_ups_gbp', 0.0):.2f}")
        vpp_log(f"[VPP]   Bonuses/referrals: {POUND}{by_kind.get('other_gbp', 0.0):.2f}")
        vpp_log(f"[VPP] Events: {s.get('events_settled', 0)} settled, "
            f"{s.get('events_pending', 0)} awaiting settlement")

        # A headline that disagrees with its own rows is worse than no
        # headline, so say which is which rather than quietly picking one.
        behind = s.get("balance_behind_gbp")
        if behind:
            vpp_log(f"[VPP] NB the balance above is Axle's last reported figure and is "
                f"{POUND}{abs(behind):.2f} {'behind' if behind > 0 else 'ahead of'} the "
                f"transactions listed here (they total "
                f"{POUND}{s.get('rows_total_gbp', 0.0):.2f}). Import the account page "
                f"to refresh it.", level="WARNING")

        age = s.get("axle_age_days")
        vpp_log(f"[VPP] Axle data imported:  {s.get('axle_fetched_local') or 'never'}"
            f"{f'  ({age:.0f} days old)' if age is not None and age >= 1 else ''}")
        if age is not None and age >= 14:
            vpp_log("[VPP] Ledger is over a fortnight old - re-import from the Axle "
                "account page to pick up newly settled events.", level="WARNING")

        vpp_log("[VPP] ---- recent events (paid / ours) ----")
        for e in s.get("events", []):
            if e["settled"]:
                paid = f"{POUND}{e['paid_gbp']:.2f} / {e['paid_kwh']:.3f} kWh"
            else:
                # Never "GBP 0.00" — settlement runs days behind the event.
                paid = "awaiting settlement"
            ours = f"{e['our_kwh']:.2f} kWh" if e["our_kwh"] is not None else "not logged"
            diff = f"  diff {e['diff_kwh']:+.3f} kWh" if e["diff_kwh"] is not None else ""
            vpp_log(f"[VPP]   {e['start_local']}-{e['end_local']}  {paid:<28} ours {ours}{diff}")

        next_ev = self._vpp_next_event_info()
        if next_ev:
            hrs = next_ev["seconds_until_start"] / 3600.0
            when = f"in {hrs:.1f}h" if hrs > 0 else "running now"
            vpp_log(f"[VPP] Next event:          {next_ev['start_local']}-{next_ev['end_local']} ({when})")
        else:
            api = self.store.get("vpp_api_error")
            vpp_log(f"[VPP] Next event:          none announced"
                f"{f'  - WARNING, Axle feed is failing: {api}' if api else ''}")
        vpp_log("[VPP] =========================================")
        return True

    def _log_axle_account_setting(self):
        """Say whether the plugin is reading the Axle account directly.

        At every save (and, until 5.147.7, every start), for the same reason the tariff override and
        the saving-session auto-join announce themselves: this one reaches OUTSIDE
        the house and reads the owner's mail to find its sign-in link. A capability
        like that being on should never be something you have to open a dialog to
        discover.
        """
        try:
            if not _as_bool(self.pluginPrefs.get("axleReadAccount"), False):
                return
            # event=True: an INFO line that must reach the EVENT log. The v5.96.0
            # rule sends ordinary VPP narration to the plugin's own file because
            # it grows per event and CliveS does not want it; this fires only at a
            # start or a save, and an armed capability that reads the owner's mail
            # is precisely the thing he should not have to go looking for. It is
            # NOT a warning — an armed state working as configured is not a fault.
            vpp_log("[VPP] Reading the Axle account directly is ON - the plugin borrows "
                    "any live sign-in link from Axle's own emails; nothing is stored.",
                    event=True)
        except Exception as exc:
            self.logger.debug(f"[VPP] Axle account setting log skipped: {exc}")

    def _check_ledger_freshness(self):
        """Compare the ledger's age against the threshold and report through
        _record_vpp_ledger_status. Pure local work — the summary is served from
        an mtime-keyed cache, so this costs nothing on a quiet tick.

        NEVER IMPORTED is reported distinctly from OLD. An empty ledger has an
        age of None, and treating that as fresh would be the absent-state fault
        this estate keeps meeting: a feed that has never delivered once would
        read healthier than one a day late.
        """
        if not self.pluginPrefs.get("axleEnabled", False):
            self._record_vpp_ledger_status("")   # not an Axle user; nothing to feed
            return

        try:
            summary = self._vpp_ledger_summary() or {}
        except Exception as exc:
            self.logger.debug(f"[VPP] Ledger freshness check skipped: {exc}")
            return

        # The verdict itself lives in vpp_ledger.ledger_problem, so a test can
        # drive it directly - see the note there. This method's remaining job is
        # to fetch the summary, read the pref and report.
        limit_days = _as_float(self.pluginPrefs.get("ledgerStaleDays"), 7.0)
        self._record_vpp_ledger_status(_vpp_ledger.ledger_problem(summary, limit_days))

    def _window_for_event_date(self, event_date):
        """(start_iso, end_iso) for the VPP window this plugin drove on a date.

        The settlement email never states the event's clock times in text - in
        the specimen they are drawn inside the chart image, where no parser can
        reach them. It does not matter: we DROVE the window, so we hold it to the
        second in our own ledger rows. The email brings the money, this brings
        the window.

        Matches on the LOCAL calendar date, because that is the date the email
        names ("Sun 16th August"), while the rows are stored in UTC - a summer
        evening event at 19:00 UTC is the 16th in both, but a late one is not.

        Review 06-12-2026 (finding 53): a date with ONE window returns that
        (start, end) pair, as before. A date with several returns a list of
        (start, end, kwh), one per window, where kwh is this plugin's own
        figure for the paid hour (window_kwh, else export_kwh, else None). The
        first match used to be returned, so both settlement mails of a
        two-event day were keyed to one window. axle_email picks by the kWh or
        refuses and names them.
        """
        try:
            ledger = _vpp_ledger.load_ledger(self._vpp_ledger_path())
        except Exception as exc:
            self.logger.debug(f"[VPP] Window lookup failed: {exc}")
            return None
        # Our own rows first - we drove those windows. Then Axle's own event
        # list, which covers events from BEFORE self-drive shipped and any we
        # did not drive at all (the plugin down, or an event we never saw).
        # Without the second source, a settlement for an event we missed can
        # never be filed, and the money would arrive with nothing recording it.
        rows = list(ledger.get("local") or [])
        rows += [e for e in ((ledger.get("axle") or {}).get("events") or [])
                 if isinstance(e, dict)]
        matches = {}      # the UTC minute the window opens -> [start, end, kwh]
        for row in rows:
            start = row.get("start_time")
            end   = row.get("end_time")
            if not start or not end:
                continue
            try:
                opened = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
                local  = _to_london(opened)
            except (TypeError, ValueError):
                continue
            if local.date() != event_date:
                continue
            # One entry per window: our own row and Axle's event for the same
            # hour are the same event, and ours (listed first) carries the kWh.
            key = (opened.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")
                   if opened.tzinfo else str(start)[:16])
            if key in matches:
                continue
            kwh = row.get("window_kwh")
            if kwh is None:
                kwh = row.get("export_kwh")
            if isinstance(kwh, bool) or not isinstance(kwh, (int, float)):
                kwh = None
            matches[key] = (str(start), str(end), kwh)
        if not matches:
            return None
        if len(matches) == 1:
            only = next(iter(matches.values()))
            return (only[0], only[1])
        return [matches[k] for k in sorted(matches)]

    def _ledger_has_figure_for(self, start_iso):
        """Does the ledger already hold Axle's own settled figure for this window?

        The question a refusal has to ask before it complains. A message we
        cannot parse matters only when nothing else has supplied the money —
        once the account import has, there is nothing for anyone to do and
        nothing to say.

        A genuine 0p row counts as a figure: Axle record a nil event as a real
        transaction, and treating it as missing would nag for ever about an
        event that settled correctly at nothing.
        """
        if not start_iso:
            return False
        try:
            ledger = _vpp_ledger.load_ledger(self._vpp_ledger_path())
            if ledger.get("load_error"):
                return False        # unknown is not "already held"
            key = str(start_iso)[:16]
            for tx in (ledger.get("axle") or {}).get("transactions") or []:
                if not isinstance(tx, dict):
                    continue
                if (tx.get("transaction_type") or "").strip() != "flex event":
                    continue
                if str(tx.get("start_time") or "")[:16] == key:
                    return True
        except Exception as exc:
            self.logger.debug(f"[VPP] Ledger check skipped: {exc}")
        return False

    def _event_is_daytime(self, event_start):
        """Return True if event_start falls within the solar generation window.

        Uses _dawn_times (first PV slot above threshold) and the hourly forecast
        (the END of the last non-zero hour) to bracket the solar window for the
        event's date. A forecast key is the START of its hour (5.152.0), so the
        sun is still up for the hour after the last non-zero key.
        Returns False if event_start is None or solar data is unavailable —
        night-event behaviour is the safe fallback.
        """
        if event_start is None:
            return False

        fcast      = self.latest_forecast_data or {}
        dawn_times = fcast.get("_dawn_times", {})

        # Convert event start to local (London) time for date lookup. An hour's
        # error here flips a dusk-edge window to "daytime" and runs mode 0x05
        # when it should run 0x06 (or the reverse — the 15-Jun-2026 PV
        # curtailment), so this must not degrade silently.
        if _london_tz() is None:
            _warn_no_tzdb()
        event_local = _to_london(event_start)

        event_date_str = event_local.strftime("%Y-%m-%d")

        # Dawn: first PV-generating slot on the event's date
        dawn = dawn_times.get(event_date_str)
        if dawn is None:
            return False   # no solar expected that day

        # Dusk: the end of the last hour with generation on the event's date.
        # Check both today and tomorrow hourly dicts.
        # 5.152.0: a key is the hour's START. Until then it was the hour's end
        # (the keys ran an hour late), so the key itself was dusk. Read as dusk
        # now it calls the last generating hour dark, an event starting in it
        # runs the night mode, and that mode curtails the panels: the
        # 07-Sep-2026 fault. battery_manager adds the same hour.
        dusk = None
        for hourly_key in ("_hourly_p50_today", "_hourly_p50_tomorrow"):
            hourly = fcast.get(hourly_key, {})
            for slot_str in sorted(hourly.keys(), reverse=True):
                if slot_str.startswith(event_date_str) and hourly[slot_str] > 0:
                    try:
                        dt_naive = (datetime.strptime(slot_str, "%Y-%m-%d %H:%M:%S")
                                    + timedelta(hours=1))
                        # Forecast slots are local wall-clock, so localise (not
                        # stamp) — see _london_localise on why that distinction
                        # cannot be hand-rolled per site.
                        dusk = _london_localise(dt_naive) or dt_naive
                    except Exception:
                        pass
                    break
            if dusk is not None:
                break

        if dusk is None:
            return False   # can't determine dusk — treat as night

        # Compare event_start against the solar window
        try:
            return dawn <= event_start <= dusk
        except TypeError:
            # Mixed tz-aware / naive — strip timezone for comparison
            def _naive(dt):
                return dt.replace(tzinfo=None) if getattr(dt, "tzinfo", None) else dt
            return _naive(dawn) <= _naive(event_start) <= _naive(dusk)

    def _export_is_daylight(self, now_utc=None):
        """Is there sun on the roof RIGHT NOW? Picks 0x05 (PV-first) over 0x06 (ESS-first).

        READ AT DRIVE TIME, NEVER LATCHED. _drive_vpp_export used to read
        store["vpp_is_daytime"], which ONLY the VPP state machine ever writes
        (_vpp_transition, on entry to VPP_ACTIVE). Every other caller of the driver
        — today the Octopus Saving Session — therefore steered on a flag left behind
        by the last VPP window, which can be days old and is not about now at all.

        Live cost, 07-Sep-2026: a Saving Session ran 18:00-19:00 BST with the flag
        stale-False from a plugin restart, so the driver chose night_export (0x06).
        PV read 932 W at 17:00:45 UTC and 0 W at 17:01:06 — twenty-one seconds after
        the mode commit — and stayed at zero for the next 57 minutes, with sunset
        still 1h42m away. Roughly 0.3-0.5 kWh of free solar thrown away and taken
        out of the battery instead (estimated from the 932 W measured at the commit
        decaying to the 25-66 W measured an hour later under 0x05; the uncurtailed
        case was never run, so it cannot be measured exactly).

        UNKNOWN RESOLVES TO DAYLIGHT, and the asymmetry is the whole argument. The
        two modes are not equal-and-opposite: daytime_export's own docstring records
        that at PV == 0 mode 0x05 "behaves exactly like night_export", so guessing
        daylight in the dark costs nothing whatever, while guessing dark in daylight
        curtails the array to zero for the length of the window. So a missing
        forecast must not fall through to 0x06. (_event_is_daytime keeps its own
        night-is-safe fallback: its other callers ask a different question — what
        the discharge floor should be, and whether a zero-PV window deserves a
        "curtailed" verdict — where an unwarranted daylight answer is the costly one.)

        The latched store flag is left alone: the post-window summary wants
        "was this a daylight window", decided once, and that is a fair question.
        """
        return self._export_daylight_view(now_utc) != "dark"

    # Live PV above this is sun on the roof whatever a dull-day forecast said.
    # The same 100 W the window summary uses for "the panels ran".
    EXPORT_DAYLIGHT_PV_W = 100
