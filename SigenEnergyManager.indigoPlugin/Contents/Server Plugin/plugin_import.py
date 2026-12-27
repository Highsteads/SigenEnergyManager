#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_import.py
# Description: The cheap-window import, cold warm-up, scheduled import and inverter register check methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The cheap-window import, cold warm-up, scheduled import and inverter register check methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 9 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(ImportControlMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_import.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class ImportControlMixin:
    def _hand_back_confirmed(self, what):
        """Self Consumption, CONFIRMED; on failure a WARNING and the per-tick retry
        (5.142.0). These hand-backs used to ignore the result and clear their
        flags anyway, leaving the healing to the verify pass alone."""
        ok = bool(self.modbus and self.modbus.connected
                  and self.modbus.set_self_consumption())
        if not ok:
            log(f"[Manager] Hand-back to Self Consumption at {what} was NOT confirmed "
                f"- retrying on the next tick", level="WARNING")
            self.store["vpp_handback_pending"] = True
        return ok

    def _set_import_cutoff(self, cutoff_pct):
        """Record (and persist) the hardware charge-cutoff backstop raised for an
        active grid import, so _verify_ems_registers maintains it instead of
        restoring 100%. Pass None (or >= 100) to clear. Mirrors
        _set_flood_prev_target — same pluginPrefs persistence caveats apply.
        """
        if cutoff_pct and float(cutoff_pct) < 100.0:
            self.store["import_charge_cutoff_pct"]    = float(cutoff_pct)
            self.pluginPrefs["importChargeCutoffPct"] = str(cutoff_pct)
        else:
            self.store["import_charge_cutoff_pct"]    = None
            self.pluginPrefs["importChargeCutoffPct"] = ""

    def _restore_import_cutoff(self):
        """Restore the hardware charge cutoff to 100% when a grid import ends.
        Best-effort — _verify_ems_registers self-heals a failed write next cycle."""
        if self.store.get("import_charge_cutoff_pct"):
            if self.modbus and self.modbus.connected:
                self.modbus.set_charge_cutoff(100.0)
            self._set_import_cutoff(None)

    def _in_flux_cheap_window(self, now=None):
        """True inside 02:00-04:58 charging window London. False when Flux code is unavailable."""
        if _flux_strategy is None:
            return False
        try:
            return bool(_flux_strategy.in_window(
                now or datetime.now(timezone.utc), _london_tz(),
                _flux_strategy.FLUX_CHEAP_START, _flux_strategy.FLUX_CHARGE_END))
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Manager] cheap-window check failed: {exc!r}")
            return False

    def _cheap_window_minimum_pct(self):
        """The agreed overnight minimum in force now, or 0.0 (5.130.0).

        flux_strategy.cheap_window_minimum_pct is the one owner of the rule: 50% while
        the Flux cheap window is open, none on a day with a booked free hour. Flux
        accounts only — the minimum is a Flux policy, and the account's tariff is what
        says so, not whether the Flux controller happens to be able to plan.
        """
        if _flux_strategy is None:
            return 0.0
        tariff_key = (self.latest_rates_data or {}).get("tariff_info", {}).get("tariff_key")
        if tariff_key != TARIFF_FLUX:
            return 0.0
        try:
            return float(_flux_strategy.cheap_window_minimum_pct(
                self._flux_site(), self._flux_commitments(),
                datetime.now(timezone.utc), _london_tz()))
        except Exception as exc:                        # noqa: BLE001
            # Fail towards the minimum, not away from it: an unreadable booking list
            # must not quietly drop the floor the night it is needed.
            self.logger.debug(f"[Manager] cheap-window minimum not worked out: {exc!r}")
            return (_flux_strategy.CHARGE_MIN_PCT
                    if self._in_flux_cheap_window() else 0.0)

    def _cheap_window_import_holding(self):
        """True when the manager's cheap-window charge has reached its level and is only
        holding it. Holding is not an owner Flux must stand aside for (5.130.0): Flux
        plans again and, if it can, takes the window back."""
        if not self.store.get("cheap_window_import_active"):
            return False
        soc = float(self.latest_inverter_data.get("batterySoc", 0.0) or 0.0)
        return soc >= float(self.store.get("import_target_soc") or 0.0) - 0.5

    def _drive_cheap_window_import(self, decision, prev_import):
        """Run the Flux cheap window for Flux when Flux cannot (5.130.0).

        Charge PV First with the hardware cutoff at the level wanted — or at the
        battery's present level when that is already higher, which is a pure hold —
        and the discharge pinned at zero, so the house runs on the cheap grid until
        04:58 exactly as Flux's own hold does. The level only ever rises inside the
        window. Ended by _end_cheap_window_import, never by reaching the target.
        """
        if not (self.modbus and self.modbus.connected):
            return
        soc    = float(self.latest_inverter_data.get("batterySoc", 0.0) or 0.0)
        target = float(decision.target_soc_pct or 0.0)
        if not self.store.get("cheap_window_import_active"):
            level   = min(100.0, max(target, round(soc, 1)))
            power_w = self._cheap_window_charge_w(decision.power_watts)
            if prev_import:
                ok = bool(self.modbus.set_charge_cutoff(level))
            else:
                ok = self._force_charge(power_w, level)
            if not ok:
                log("[Manager] The cheap-window charge could not be started (the inverter "
                    "refused the command or did not answer); retrying next tick",
                    level="WARNING")
                return
            self.store["import_active"]              = True
            self.store["cheap_window_import_active"] = True
            self.store["import_target_soc"]          = level
            _note_export_stopped(self, self.store.get("export_active"))
            self.store["export_active"]              = False
            if level > soc + 0.5:
                self.store["had_import_today"] = True
            self._set_import_cutoff(level)
            # Best effort, as for a Happy Hour: _verify_ems_registers expects zero
            # for as long as the cheap-window import runs and re-asserts it.
            self.modbus.set_discharge_limit(0)
            log(f"[Manager] {decision.reason}")
            return
        # 5.130.1: keep the charge inside the site's import headroom as the house
        # load moves (an EV on a 2am timer, say), as the Flux planner does.
        allowed = self._cheap_window_charge_w(decision.power_watts)
        if abs(allowed - int(self.store.get("import_power_w") or 0)) >= 500:
            if self.modbus.set_charge_limit(allowed):
                self.store["import_power_w"] = allowed
        current = float(self.store.get("import_target_soc") or 0.0)
        if target >= current + 1.0:
            level = min(100.0, target)
            if self.modbus.set_charge_cutoff(level):
                self.store["import_target_soc"] = level
                self.store["had_import_today"]  = True
                self._set_import_cutoff(level)
                log(f"[Manager] Cheap-window charge now to {level:.0f}%: {decision.reason}")

    def _cheap_window_charge_w(self, requested_w):
        """The fallback charge power, inside the site's import headroom (5.130.1).

        The same rule as flux_strategy.import_headroom_w: the verified site import
        limit less what the house is drawing net of the panels, and never above the
        inverter's rating. The inverter's own import cap (registers 40040-41, held
        by the verify pass while Flux is armed) enforces the limit at the meter as
        well; this keeps the request honest when that cap is not being asserted.
        An unverified site limit falls back to the inverter rating, as before.
        """
        inv_w = int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000)
        power = min(int(requested_w or inv_w), inv_w)
        try:
            site = self._flux_site()
            if site.import_limit_verified and site.import_limit_w > 0:
                inv = self.latest_inverter_data or {}
                house_net = max(0.0, float(inv.get("homePowerWatts", 0) or 0)
                                - max(0.0, float(inv.get("pvPowerWatts", 0) or 0)))
                power = min(power, int(site.import_limit_w - house_net))
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Manager] cheap-window headroom not worked out: {exc!r}")
        return max(0, power)

    # ---- the cold-night warm-up (5.147.0) -----------------------------------

    def _cold_warmup_tick(self):
        """Self-locking, and never lets a fault here stop the tick."""
        with self._state_lock:
            try:
                self._cold_warmup_step()
            except self.StopThread:
                raise    # plugin shutdown (self.sleep in a Modbus read): not a fault
            except Exception:                           # noqa: BLE001
                self.logger.exception("[Warm-up] The cold-night warm-up raised")

    def _coldest_pack_c(self):
        """The coldest pack in degrees C, or None when there is no usable reading.
        No reading is no information: it must never count as a cold battery."""
        try:
            value = float((self.latest_inverter_data or {}).get("batteryMinTempC"))
        except (TypeError, ValueError):
            return None
        return value if -40.0 <= value <= 80.0 else None

    def _cold_warmup_blocker(self):
        """Why the warm-up may not hold the inverter right now, or "".

        Everything that outranks Flux outranks this, bar a weather warning, which
        writes nothing and is what a cold night usually comes with.
        """
        if not FLUX_AVAILABLE or not self._flux_owns_cheap_window():
            return "Flux is not set to run the cheap window"
        if self._flux_owns_control():
            return "Flux holds the inverter"
        owner = self._flux_other_owner()
        if owner and not str(owner).startswith(FLUX_OWNER_WARNING_PREFIX):
            return owner
        return ""

    def _another_writer_has_the_inverter(self):
        """True when something other than the warm-up is driving the inverter."""
        mine = self.store.get("cold_warmup_active")
        self.store["cold_warmup_active"] = False
        try:
            return bool(self._flux_owns_control() or self._inverter_in_use())
        finally:
            self.store["cold_warmup_active"] = mine

    def _cold_warmup_recent(self):
        """True while the warm-up runs and for two minutes after it ends, which is
        how long its charge mode can still be on the inverter or in a reading."""
        if self.store.get("cold_warmup_active"):
            return True
        ended = float(self.store.get("cold_warmup_ended_at") or 0.0)
        return 0.0 <= time.time() - ended <= COLD_WARMUP_RECENT_S

    def _cold_warmup_step(self):
        """Warm a cold battery with a small charge just before the cheap window.

        24-Nov-2026: the coldest pack was at 4.4 C at 02:00, the battery took
        0.64 kW for 13 minutes whatever was asked of it, and the charge ended at
        86.9% where 97 to 99% is usual. That is about 3 kWh never bought at the
        cheap rate, which comes straight off the 4pm sale. Against it: up to half
        an hour of the house and a 1 kW charge at the day rate, a few pence.

        It is NOT an owner Flux stands aside for and NOT a manager import: either
        would start the five-minute stand-down and cost the start of the very
        charge this is for. At 02:00 it lets go with no writes; Flux, which runs
        next on the same tick, writes its own mode and limits over the top, and if
        Flux cannot plan, the manager's fallback or the verify pass does.

        It is not recorded as a day-rate import either. That record stands the
        whole peak sale down, which is right for a real purchase and wrong for
        half a kWh bought so the cheap charge can run.
        """
        now_utc = datetime.now(timezone.utc)
        active  = bool(self.store.get("cold_warmup_active"))
        in_cheap = _flux_cheap_window_open(now_utc)

        if active:
            if in_cheap:
                temp  = self._coldest_pack_c()
                start = self.store.get("cold_warmup_start_c")
                mins  = (time.time() - float(self.store.get("cold_warmup_started_at")
                                             or time.time())) / 60.0
                self.store["cold_warmup_active"]   = False
                self.store["cold_warmup_ended_at"] = time.time()
                log(f"[Warm-up] The cheap window is open, so the warm-up has ended "
                    f"and the overnight charge takes over. In {mins:.0f} minutes the "
                    f"coldest battery pack went from {_spoken_c(start)} to "
                    f"{_spoken_c(temp)}")
                return
            blocker = self._cold_warmup_blocker()
            if not blocker:
                return                                  # running, nothing to do
            if self._another_writer_has_the_inverter():
                # It has written its own mode and limits already. A hand-back now
                # would put Self Consumption over the top of a live import or a
                # paid export, so let go with no writes, as the Flux supervisor does.
                self.store["cold_warmup_active"]   = False
                self.store["cold_warmup_ended_at"] = time.time()
                log(f"[Warm-up] Stopped early: {blocker}")
                return
            # Nothing else is driving (a paused manager, Flux switched off), so the
            # charge mode is still ours to take off.
            if not (self.modbus and self.modbus.connected
                    and self.modbus.set_self_consumption()):
                return                                  # ours until it is handed back
            self.store["cold_warmup_active"]   = False
            self.store["cold_warmup_ended_at"] = time.time()
            log(f"[Warm-up] Stopped early and the inverter handed back: {blocker}")
            return

        if in_cheap or not FLUX_AVAILABLE or not COLD_WARMUP_ENABLED:
            return
        temp = self._coldest_pack_c()
        if temp is None or temp >= COLD_WARMUP_BELOW_C:
            return
        lead = (COLD_WARMUP_LONG_LEAD_MIN if temp < COLD_WARMUP_VERY_COLD_C
                else COLD_WARMUP_LEAD_MIN)
        try:
            opens = _flux_strategy.next_cheap_start(now_utc, _london_tz())
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Warm-up] next cheap window not worked out: {exc!r}")
            return
        minutes = (opens - now_utc).total_seconds() / 60.0
        if not 0.0 < minutes <= lead:
            return
        try:
            soc = float((self.latest_inverter_data or {}).get("batterySoc"))
        except (TypeError, ValueError):
            return
        if soc >= COLD_WARMUP_MAX_SOC_PCT:
            return
        if not (self.modbus and self.modbus.connected):
            return
        if self._cold_warmup_blocker():
            return
        # Through the one door every charge uses, so the verify pass and the
        # charge agree on the mode and a running solar overflow is ended.
        if not self._force_charge(COLD_WARMUP_W, 100.0):
            if self.store.get("cold_warmup_refused_day") != _local_today_str():
                self.store["cold_warmup_refused_day"] = _local_today_str()
                log("[Warm-up] The warm-up charge could not be started (the inverter "
                    "refused the command or did not answer); trying again each tick "
                    "until the cheap window opens", level="WARNING")
            return
        self.store["cold_warmup_active"]     = True
        self.store["cold_warmup_started_at"] = time.time()
        self.store["cold_warmup_start_c"]    = temp
        log(f"[Warm-up] The coldest battery pack is at {_spoken_c(temp)}, and a cold "
            f"battery charges slowly, so a small charge of {COLD_WARMUP_W / 1000:.0f} kW "
            f"is running for the {minutes:.0f} minutes until the cheap window opens "
            f"at {opens.astimezone(_london_tz()):%H:%M}, to "
            f"warm it. The house runs on the grid until then")

    def _stop_overnight_charge_at_cutoff(self):
        """End the fallback charge on the fast tick, not the minute-long evaluation."""
        with self._state_lock:
            if (self.store.get("cheap_window_import_active")
                    and not self._in_flux_cheap_window()
                    and not self._flux_owns_control()):
                self._end_cheap_window_import("the overnight charging window has closed")

    def _end_cheap_window_import(self, why):
        """Hand the manager's cheap-window charge back to self consumption."""
        soc = float(self.latest_inverter_data.get("batterySoc", 0.0) or 0.0)
        self.store["cheap_window_import_active"] = False
        self.store["import_active"]              = False
        self.store["import_target_soc"]          = 0.0
        if self.modbus and self.modbus.connected:
            if not self.modbus.set_self_consumption():
                log("[Manager] Cheap-window hand-back to Self Consumption was NOT "
                    "confirmed - retrying on the next tick", level="WARNING")
                self.store["vpp_handback_pending"] = True
        else:
            self.store["vpp_handback_pending"] = True
        # Unconditional (review 02-10-2026). Inside the connected branch only, a
        # hand-back with the socket down kept the ceiling RECORDED, so the verify
        # pass went on expecting it and Flux's release restored it: PV could not
        # charge past ~55% for the rest of the day. It skips the write while
        # disconnected and clears the record, so the verify pass puts 100% back.
        self._restore_import_cutoff()
        log(f"[Manager] Cheap-window charge ended ({why}) with the battery at {soc:.0f}%")

    def _forget_cheap_window_import(self, why):
        """Drop the bookkeeping, with NO writes, when Flux has taken the window back.

        Flux owns the registers now and has written its own; a hand-back here would
        put mode 2 over its charge. Clearing the cutoff record keeps Flux's 04:58
        release from restoring the manager's old ceiling.
        """
        self.store["cheap_window_import_active"] = False
        self.store["import_active"]              = False
        self.store["import_target_soc"]          = 0.0
        self._set_import_cutoff(None)
        log(f"[Manager] Cheap-window charge handed to Flux ({why}).")

    def _note_cheap_window_result(self):
        """Once a day after 04:58 on Flux: what the window ACHIEVED, against the
        minimum it was set (5.130.0). A configured target is not an achieved one, and
        the two-week review of the 50% rule needs the achieved figure for every night.

        One line in the event log (a WARNING when the minimum was missed) and one JSON
        line in cheap_window_results.jsonl beside the plugin's other records.
        """
        if _flux_strategy is None:
            return
        tariff_key = (self.latest_rates_data or {}).get("tariff_info", {}).get("tariff_key")
        if tariff_key != TARIFF_FLUX:
            return
        tz  = _london_tz()
        now = datetime.now(timezone.utc)
        if self._in_flux_cheap_window(now):
            # Remember, through the window, the minimum that applied and who ran it.
            minimum = self._cheap_window_minimum_pct()
            rec = self.store.get("cheap_window_watch") or {}
            day = str(now.astimezone(tz).date())
            if rec.get("day") != day:
                rec = {"day": day, "minimum_pct": 0.0, "manager_ran": False,
                       "flux_ran": False, "flux_reason": ""}
            rec["minimum_pct"] = max(float(rec.get("minimum_pct") or 0.0), minimum)
            if self.store.get("cheap_window_import_active"):
                rec["manager_ran"] = True
            if self._flux_owns_control():
                rec["flux_ran"] = True
            else:
                rec["flux_reason"] = str(self.store.get("flux_status") or "")[:200]
            self.store["cheap_window_watch"] = rec
            return
        rec = self.store.get("cheap_window_watch") or {}
        local = now.astimezone(tz)
        if (not rec or rec.get("day") != str(local.date()) or rec.get("reported")
                or local.time() < _flux_strategy.FLUX_CHARGE_END):
            return
        rec["reported"] = True
        self.store["cheap_window_watch"] = rec
        soc     = float(self.latest_inverter_data.get("batterySoc", 0.0) or 0.0)
        minimum = float(rec.get("minimum_pct") or 0.0)
        who = ("Flux ran the window" if rec.get("flux_ran") and not rec.get("manager_ran")
               else "the manager ran the window because Flux could not"
               if rec.get("manager_ran") else "nothing ran the window")
        # 5.130.1: met means AT the minimum. A reading a fraction under it is said
        # as such, with the gap, rather than counted as met (the old one-point
        # allowance recorded 49% as a success).
        short = round(max(0.0, minimum - soc), 1)
        if minimum <= 0:
            msg = (f"[Overnight] Overnight charging ended with the battery at {soc:.0f}% "
                   f"({who}; no minimum tonight - a free hour is booked)")
            level = "INFO"
        elif short < 0.05:
            msg = (f"[Overnight] Overnight charging ended with the battery at {soc:.1f}%, "
                   f"which meets the {minimum:.0f}% minimum ({who})")
            level = "INFO"
        elif short <= 1.0:
            msg = (f"[Overnight] Overnight charging ended with the battery at {soc:.1f}%, "
                   f"{short:.1f} points under the {minimum:.0f}% minimum ({who})")
            level = "WARNING"
        else:
            msg = (f"[Overnight] Overnight charging ended with the battery at {soc:.0f}%, "
                   f"BELOW the {minimum:.0f}% minimum, {short:.1f} points short ({who}"
                   + (f"; Flux said: {rec.get('flux_reason')}" if rec.get("flux_reason")
                      and not rec.get("flux_ran") else "") + ")")
            level = "WARNING"
        log(msg, level=level)
        try:
            path = os.path.join(self.data_dir, "cheap_window_results.jsonl")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "day": rec.get("day"), "soc_at_close_pct": round(soc, 1),
                    "minimum_pct": minimum, "flux_ran": bool(rec.get("flux_ran")),
                    "manager_ran": bool(rec.get("manager_ran")),
                    "flux_reason": rec.get("flux_reason", ""),
                    "met": bool(minimum <= 0 or short < 0.05),
                    "short_pct": short}) + "\n")
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Overnight] result not recorded: {exc!r}")

    def _driven_export_owns_registers(self):
        """True while a self-driven export window owns the mode and limit registers.

        TWO things drive the inverter through _drive_vpp_export — an Axle VPP window
        and an Octopus Saving Session — and both must be able to hold a mode the
        verify loop would otherwise "correct". Gating on vpp_state alone saw only
        the first. A Saving Session leaves vpp_state IDLE with export_active True,
        so _verify_ems_registers expected 0x06 and would have overwritten a bank
        (0x02) or daytime-discharge (0x05 + charge 0) window inside 60 seconds, then
        put the charge cap back to inverter max — and _drive_vpp_export only writes
        the mode on a sub-mode CHANGE, so nothing would ever have healed it. A
        silently unpaid window, with one WARNING line to show for it.

        Live near-miss 07-Sep-2026: the session survived only because a stale
        vpp_is_daytime picked night_export (0x06), the one sub-mode verify agrees
        with. The persisted flag was left True by that evening's VPP window, so the
        NEXT session would have picked 0x05 and been fought. Fixed here and in
        _export_is_daylight together — either alone still loses the window.

        VPP_PRE_CHARGING stays in the list: pre-charge writes the VPP floors and
        may put the inverter in Self Consumption. The export re-assert itself is
        additionally gated on export_active, which pre-charge does not set. A
        pre-charge that left the floors to a running Flux sale owns nothing, nor
        does a window that sale is carrying.
        """
        if (self.store.get("vpp_state", VPP_IDLE) in (VPP_PRE_CHARGING, VPP_ACTIVE)
                and not self._vpp_shares_flux()):
            return True
        return bool(self.store.get("saving_session_export_active"))

    def _force_charge(self, power_w, cutoff):
        """Start a grid import in Charge PV First and remember how it was started.

        The one door every manager import goes through, so the mode the verify
        pass expects and the mode the import wrote cannot disagree. See
        EMS_CHARGE_PV_FIRST for why PV First.

        5.136.0: an import replaces Solar Overflow, so it ends it here. Overflow
        starting already cleared import_active; nothing cleared the other way, and
        the stale overflow cap is what held the 25-Oct-2026 free hour to 200 W.
        """
        ok = self.modbus.force_charge(power_w, cutoff_soc=cutoff, pv_first=True)
        if ok:
            # 5.141.0: no end time unless the caller sets one, so an end left by an
            # earlier import can never stop this one.
            self.store["import_until"]          = None
            self.store["import_ems_mode"]       = EMS_CHARGE_PV_FIRST
            self.store["import_power_w"]        = int(power_w)
            self.store["import_rise"]           = None      # see _import_has_stalled
            self.store["pv_first_short_passes"] = 0
            self.store["solar_overflow_active"]       = False
            self.store["solar_overflow_charge_cap_w"] = 0
        return ok

    def _import_ems_mode(self):
        """The Command Charging mode the running import should hold.

        PV First unless this import has fallen back. An import restored after a
        restart has no record, and gets PV First too: the fallback check re-proves
        it within two passes if it is wrong.
        """
        mode = self.store.get("import_ems_mode")
        return mode if mode in _IMPORT_EMS_MODES else EMS_CHARGE_PV_FIRST

    def _check_pv_first_charge(self):
        """Fall back to Grid First if PV First is not topping up from the grid.

        The failure this catches is PV First behaving as "PV only": the battery
        then takes what the sun gives and nothing more, which in a free hour
        wastes the free electricity and at night charges nothing at all. It is
        judged from the battery, not the grid: in PV First the battery should
        take the commanded rate, sun first and grid for the rest. A battery
        taking no more than the sun, well short of that rate, is the grid not
        coming in. Skipped near the charge cutoff, where the battery slows by
        design, and after one fallback per import, so it cannot flap.
        """
        if not self.store.get("import_active") or self._import_ems_mode() != EMS_CHARGE_PV_FIRST:
            return
        inv = self.latest_inverter_data or {}
        try:
            batt_w = float(inv.get("batteryPowerWatts"))
            pv_w   = max(0.0, float(inv.get("pvPowerWatts")))
            soc    = float(inv.get("batterySoc"))
        except (TypeError, ValueError):
            return                          # no reading: judge nothing
        limit_w = float(self.store.get("import_power_w") or 0.0)
        cutoff  = float(self.store.get("import_charge_cutoff_pct") or 100.0)
        if limit_w <= 0 or soc >= min(cutoff - 3.0, 92.0):
            self.store["pv_first_short_passes"] = 0
            return
        short = batt_w < 0.8 * limit_w and batt_w - pv_w < 500.0
        if not short:
            self.store["pv_first_short_passes"] = 0
            return
        passes = int(self.store.get("pv_first_short_passes") or 0) + 1
        self.store["pv_first_short_passes"] = passes
        if passes < PV_FIRST_SHORTFALL_PASSES:
            return
        # 5.136.0: read the charge limit before blaming the mode. On 25-Oct-2026
        # the battery was held at 200 W by a stale Solar Overflow cap; this check
        # switched to Grid First, which cannot lift a limit and turned the panels
        # off for 55 minutes. A limit well below the import's rate is the fault.
        actual_limit_w = None
        if self.modbus and self.modbus.connected:
            actual_limit_w = self.modbus.read_charge_limit()
        if actual_limit_w is not None and actual_limit_w < 0.8 * limit_w:
            log(f"[Manager] The grid import is not reaching the battery because the "
                f"inverter's charge limit is {actual_limit_w:.0f} W, not the "
                f"{limit_w:.0f} W this import set. Putting the limit back and keeping "
                f"Charge PV First.", level="WARNING")
            self.modbus.set_charge_limit(int(limit_w))
            self.store["pv_first_short_passes"] = 0
            return
        log(f"[Manager] The grid import is not reaching the battery in Charge PV "
            f"First: the battery is taking {batt_w:.0f} W against the {limit_w:.0f} W "
            f"asked for, with the sun giving {pv_w:.0f} W. Switching this import to "
            f"Charge Grid First, which holds the panels back but does charge.",
            level="WARNING")
        if self.modbus and self.modbus.connected and \
                self.modbus.set_remote_ems_mode(EMS_CHARGE_GRID_FIRST):
            self.store["import_ems_mode"] = EMS_CHARGE_GRID_FIRST
        self.store["pv_first_short_passes"] = 0

    def _verify_ems_registers(self):
        """Read back HOLD_ESS_MAX_DISCHARGE and HOLD_ESS_MAX_CHARGE and correct if wrong.

        These registers persist on the inverter across mode changes. A previous
        force_discharge() or force_charge() call can leave a stale limit that
        caps battery output in self-consumption mode. This runs every manager
        evaluation cycle as a self-healing guard.

        THE CADENCE IS 60 SECONDS, not the "~15 min" this docstring claimed until
        v5.91.0. MANAGER_EVAL_INTERVAL has been 60 since the manager was split
        from the Modbus poll, and a live count over the 05-Sep-2026 VPP window
        found 55 runs in the hour. The stale figure was not harmless: it was the
        stated basis for sizing a failed hand-back at "~1.25 kWh" in
        _end_vpp_export, a figure 15x too large.

        Expected values:
          - export_active: discharge limit = inverter max (night_export uses export limit register,
                           not discharge register, to cap grid flow; battery must be free to supply
                           house load + grid simultaneously)
          - import_active: mode = Charge PV First (Grid First if the import fell
                           back), charge limit = the import's own rate (5.136.0,
                           even with a stale overflow flag), discharge = inverter max
          - a Happy Hour import: discharge = 0 (v5.112.0 — the house runs on the free grid)
          - otherwise:     both limits = inverter max (unrestricted self-consumption)
        """
        if not self.modbus or not self.modbus.connected:
            return

        # --- Remote EMS enable (register 40029), 5.142.0 ---
        # Every mode this plugin writes needs Remote EMS on. Only the mode
        # register (40031) was checked, so an inverter reboot or the Sigen app
        # taking control could leave 40031 reading as expected while the import
        # or export it described did nothing at all. Checked only while the plugin
        # is driving something, so the Return to Local EMS action is respected.
        if self._inverter_in_use():
            enabled = self.modbus.read_remote_ems_enabled()
            if enabled is False:
                log("[Verify] Remote EMS was found switched OFF while the plugin is "
                    "driving the inverter - switching it back on", level="WARNING")
                self.modbus.enable_remote_ems()

        inv_max_w = int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000)

        # Always expect inverter max — night_export() uses HOLD_GRID_MAX_EXPORT_LIMIT
        # (not the discharge register) to constrain grid flow.
        expected_discharge_w = inv_max_w
        # Except inside a free Happy Hour, where the import pins the battery's
        # discharge at zero so the house draws the free grid power instead. This
        # pass must hold that, not "correct" it back to maximum.
        if self.store.get("happy_hour_import_active"):
            expected_discharge_w = 0
        # 5.130.0: and inside the manager's cheap-window charge, which holds the
        # battery for the house to run on the cheap grid, as Flux's hold does.
        if self.store.get("cheap_window_import_active"):
            expected_discharge_w = 0

        # A running import owns the charge limit: it is the rate _force_charge
        # wrote (5.130.1: the cheap window sizes it to the site headroom).
        # 5.136.0: checked BEFORE solar overflow. The 25-Oct-2026 free hour ran
        # with the overflow flag still set, and this pass put its 200 W cap back
        # a minute into the import, so the battery took 0.27 kWh of a free 4 kWh.
        # During solar overflow the charge limit is intentionally reduced.
        # Use the stored cap as the expected value so verify() doesn't fight it.
        if self.store.get("import_active"):
            # Review 06-12-2026: a stored 0 W is a real rate (the cheap window sizes
            # the charge to the site headroom, and no headroom is 0), not a missing
            # one. `or inv_max_w` read it as missing and put the full rate back.
            _stored_w = self.store.get("import_power_w")
            expected_charge_w = inv_max_w if _stored_w is None else int(_stored_w)
        elif self.store.get("cold_warmup_active"):
            expected_charge_w = COLD_WARMUP_W          # 5.147.0: the warm-up's cap
        elif self.store.get("solar_overflow_active"):
            expected_charge_w = self.store.get("solar_overflow_charge_cap_w", inv_max_w)
        else:
            expected_charge_w = inv_max_w

        # --- EMS mode ---
        # Skip while a self-driven export (VPP window OR Saving Session) owns the
        # inverter mode, so the verify loop cannot overwrite the driver's 0x02/0x05/
        # 0x06 with our self-consumption expectation. Normal verification resumes the
        # moment the window ends. See _driven_export_owns_registers for why the old
        # vpp_state-only test was not enough.
        mode_names = {0x02: "Self Consumption", 0x03: "Charge Grid First",
                      0x04: "Charge PV First",
                      0x05: "Discharge PV First", 0x06: "Discharge ESS First"}
        _export_driven = self._driven_export_owns_registers()
        if not _export_driven:
            # Determine what mode the inverter should be in based on store flags.
            # After a restart all flags are False, so expected_mode = 0x02 (Self Consumption).
            # If the inverter is stuck in 0x06 (Discharge ESS First) from overnight export
            # this will catch and correct it on the next manager tick.
            if self.store.get("export_active"):
                expected_mode = 0x06  # Discharge ESS First
            elif self.store.get("import_active"):
                expected_mode = self._import_ems_mode()   # PV First unless it fell back
            elif self.store.get("cold_warmup_active"):
                expected_mode = EMS_CHARGE_PV_FIRST       # 5.147.0: the warm-up
            else:
                expected_mode = 0x02  # Max Self Consumption

            # This evidence must describe the inverter AFTER any correction.
            # An old Charge Grid First read survived a successful 5am hand-back
            # and falsely blocked the whole afternoon's Flux export (26-Oct-2026).
            # Clear first: an unreadable register must not revive an earlier read.
            self.store["remote_ems_mode_seen"] = (None, 0.0)
            actual_mode = self.modbus.read_ems_mode()
            # 5.142.0: either charge mode. Manager imports have used Charge PV
            # First (0x04) since 5.136.0, so testing 0x03 alone never fired for
            # them. The Flux executor drives 0x02/0x03/0x05 only.
            if (actual_mode in _IMPORT_EMS_MODES and expected_mode == 0x02
                    and not self.store.get("happy_hour_import_active")
                    and self.store.get("vpp_state", VPP_IDLE) == VPP_IDLE
                    and not self._recent_flux_cheap_charge()
                    and not self._cold_warmup_recent()):
                # An unknown charge found after a restart may really have bought
                # day-rate energy. Record it BEFORE stopping it. Only a known,
                # recent cheap-window handover is exempt from this inference.
                self._note_day_rate_import()
            if actual_mode is not None and actual_mode != expected_mode:
                log(
                    f"[Verify] EMS mode mismatch: inverter={mode_names.get(actual_mode, actual_mode)} "
                    f"expected={mode_names.get(expected_mode, expected_mode)} - correcting",
                    level="WARNING",
                )
                self.modbus.set_remote_ems_mode(expected_mode)
                # A successful command is not a measurement. If it did not take,
                # retain the observed charging mode so day-rate protection fires.
                actual_mode = self.modbus.read_ems_mode()
            if actual_mode is not None:
                self.store["remote_ems_mode_seen"] = (actual_mode, time.time())
        elif self.store.get("export_active"):
            # v5.91.0: extracted so _log_vpp_snapshot can run the SAME checks
            # on the registers it has already read, instead of only filing them.
            self._verify_vpp_export_registers()

        # --- Discharge limit and charge limit ---
        # Skip while a self-driven export owns these registers (night_export sets the
        # discharge limit to inverter max; daytime_export pins the charge limit to 0).
        # A stray write here once caused a brief 2kW grid import (10-Apr-2026) when the
        # solar_overflow charge cap was written back mid-window — and writing the charge
        # limit back to inverter max under a Saving Session's 0x05 would resurrect the
        # v5.29.0 missed-dispatch failure, which is the other half of this gate.
        if not _export_driven:
            actual_discharge_w = self.modbus.read_discharge_limit()
            if actual_discharge_w is not None:
                if abs(actual_discharge_w - expected_discharge_w) > 200:
                    log(
                        f"[Verify] Discharge limit mismatch: inverter={actual_discharge_w}W "
                        f"expected={expected_discharge_w}W - correcting",
                        level="WARNING",
                    )
                    self.modbus.set_discharge_limit(expected_discharge_w)

            actual_charge_w = self.modbus.read_charge_limit()
            if actual_charge_w is not None:
                if abs(actual_charge_w - expected_charge_w) > 200:
                    log(
                        f"[Verify] Charge limit mismatch: inverter={actual_charge_w}W "
                        f"expected={expected_charge_w}W - correcting",
                        level="WARNING",
                    )
                    self.modbus.set_charge_limit(expected_charge_w)

        # --- Discharge cutoff (health floor, register 40048) ---
        # This register physically stops battery discharge. It is only written by
        # VPP code, so on systems without VPP activity it drifts to whatever the
        # inverter factory default is (typically 5%). Verify every cycle so the
        # hardware floor always matches the plugin's batteryHealthCutoff preference.
        # Skip if VPP has temporarily raised the cutoff — the VPP state machine owns it.
        # Skip if flood prevention has temporarily raised the cutoff — it owns it too.
        if not self.store.get("vpp_cutoff_raised") and not self.store.get("flood_prev_target_soc"):
            self.store["raised_floor_unconfirmed"] = False   # nothing raised to restore
            # ONE owner for this register. This used to read batteryHealthCutoff
            # directly, so any floor another policy had raised was pulled back to
            # 1% within a minute of that policy handing over.
            expected_cutoff_pct = self._absolute_cutoff_pct()
            actual_cutoff_pct   = self.modbus.read_discharge_cutoff()
            if actual_cutoff_pct is not None:
                if abs(actual_cutoff_pct - expected_cutoff_pct) > 0.5:
                    log(
                        f"[Verify] Discharge cutoff mismatch: inverter={actual_cutoff_pct:.1f}% "
                        f"expected={expected_cutoff_pct:.1f}% - correcting",
                        level="WARNING",
                    )
                    self.modbus.set_discharge_cutoff(expected_cutoff_pct)
        elif self.store.get("raised_floor_unconfirmed"):
            self._reassert_raised_floor()

        # --- Backup reserve (the economic floor, register 40046) ---
        # Owned only while Flux is armed; see _absolute_cutoff_pct for why the
        # reserve lives here rather than on 40048. Not gated on the VPP flag: the
        # VPP floor is on 40048, and this value already excludes an event that is
        # being dispatched.
        if self._owns_backup_reserve():
            expected_backup = self._policy_discharge_floor_pct()
            actual_backup   = self.modbus.read_backup_soc()
            if actual_backup is not None and abs(actual_backup - expected_backup) > 0.5:
                # TWO DIFFERENT EVENTS LOOK THE SAME HERE. If the register still
                # holds what THIS plugin last wrote, nothing drifted: the policy
                # moved (a dispatch began, so its own energy stopped being held
                # back) and this is the planned follow-up — live 21-Sep-2026 the
                # Axle pre-charge wrote 25.7% at 18:00:56, the Saving Session
                # began at 18:01:13, and the correct floor became 20%. Only a value
                # the plugin did NOT write is drift worth a warning.
                if self._backup_is_our_own(actual_backup):
                    log(f"[Verify] Backup reserve {actual_backup:.1f}% -> "
                        f"{expected_backup:.1f}%: the energy held back for grid "
                        f"events has changed.")
                else:
                    log(f"[Verify] Backup reserve mismatch: inverter={actual_backup:.1f}% "
                        f"expected={expected_backup:.1f}% - correcting", level="WARNING")
                self._set_backup_reserve(expected_backup)

        # --- Whole-site grid import cap (registers 40040-41) ---
        # Asserted only once the site limit is verified. Enforced by the inverter at
        # the meter, so a load that switches on between Flux decisions trims the
        # battery charge at once instead of waiting for the next plan.
        if self._flux_armed() and _as_bool(self.pluginPrefs.get("fluxSiteImportVerified", False)):
            limit_w = int(_as_float(self.pluginPrefs.get("fluxSiteImportLimitKw"), 0.0) * 1000)
            if limit_w > 0:
                actual_w = self.modbus.read_grid_import_limit()
                if actual_w is not None and abs(actual_w - limit_w) > 100:
                    log(f"[Verify] Grid import cap mismatch: inverter={actual_w} W "
                        f"expected={limit_w} W - correcting", level="WARNING")
                    self.modbus.set_grid_import_limit(limit_w)

        # --- Charge cutoff (import backstop, register 40047) ---
        # Raised only while a grid import is active (hardware ceiling in case the
        # plugin dies mid-import); expected 100% at all other times. VPP never
        # writes this register, so no VPP-state gating is needed.
        expected_charge_cutoff = self.store.get("import_charge_cutoff_pct") or 100.0
        actual_charge_cutoff   = self.modbus.read_charge_cutoff()
        if actual_charge_cutoff is not None:
            if abs(actual_charge_cutoff - expected_charge_cutoff) > 0.5:
                log(
                    f"[Verify] Charge cutoff mismatch: inverter={actual_charge_cutoff:.1f}% "
                    f"expected={expected_charge_cutoff:.1f}% - correcting",
                    level="WARNING",
                )
                self.modbus.set_charge_cutoff(expected_charge_cutoff)

    def _check_scheduled_import(self):
        # v5.45.0: commands hardware from store state — runs under the lock.
        with self._state_lock:
            return self._check_scheduled_import_impl()

    def _scheduled_import_missed_its_window(self, now_utc):
        """True when a time-of-use tariff's cheap window has closed (5.124.0).

        Only the time-of-use tariffs, whose schedule is always their cheap window.
        Tracker, Agile and Flexible schedule at other times on purpose.
        """
        try:
            tariff = self._build_tariff_data()
            if tariff.tariff_key not in (TARIFF_GO, TARIFF_FLUX, TARIFF_IGO, TARIFF_IFLUX):
                return False
            if not (tariff.cheap_start and tariff.cheap_end):
                return False
            hm = now_utc.astimezone(_london_tz()).strftime("%H:%M")
            start, end = tariff.cheap_start, tariff.charging_end
            inside = (start <= hm < end) if start < end else (hm >= start or hm < end)
            return not inside
        except Exception as exc:                            # noqa: BLE001
            self.logger.debug(f"[Manager] cheap-window check failed: {exc!r}")
            return False

    def _import_window_end_utc(self, now_utc):
        """When a manager grid import started NOW must stop: the end of the
        time-of-use cheap window it started in (5.141.0), or None.

        On Agile a charge stops at the next 4pm, when the evening peak begins (5.155.2,
        and since 5.157.1 one begun by night as well): a cold battery takes a slow charge,
        which ran on into it. The manager then decides afresh.

        None for Tracker and Flexible, which have no single window, and for
        an import started outside the window (an Axle cover bought at the day rate
        on purpose). Same tariffs and same window as
        _scheduled_import_missed_its_window.
        """
        try:
            tariff = self._build_tariff_data()
            if tariff.tariff_key == TARIFF_AGILE:
                here = now_utc.astimezone(_london_tz())
                day  = here.date() + timedelta(days=1 if here.hour >= AGILE_PEAK_HOUR else 0)
                peak = _london_localise(datetime.combine(day, dtime(AGILE_PEAK_HOUR)))
                return peak.astimezone(timezone.utc) if peak else None
            if tariff.tariff_key not in (TARIFF_GO, TARIFF_FLUX, TARIFF_IGO, TARIFF_IFLUX):
                return None
            start, end = tariff.cheap_start, tariff.charging_end
            if not (start and end):
                return None
            local = now_utc.astimezone(_london_tz())
            hm    = local.strftime("%H:%M")
            inside = (start <= hm < end) if start < end else (hm >= start or hm < end)
            if not inside:
                return None
            end_h, end_m = (int(x) for x in end.split(":"))
            end_date = local.date() if hm < end else local.date() + timedelta(days=1)
            end_local = _london_localise(datetime.combine(end_date, dtime(end_h, end_m)))
            if end_local is None:
                return None
            return end_local.astimezone(timezone.utc)
        except Exception as exc:                            # noqa: BLE001
            self.logger.debug(f"[Manager] import window end unknown: {exc!r}")
            return None

    def _end_import_past_its_window(self, now_utc=None):
        """Stop a manager grid import once its cheap window has closed (5.141.0).

        An import used to end only on reaching its target SOC, so a slow charge
        (a cold battery, the BMS tapering near full) went on buying at the day or
        peak rate. The cheap-window charge and a free Happy Hour have their own
        ends and are left to them. Returns True when it stopped one; the manager
        then decides afresh, and may start a new import if it still wants one.
        """
        until = self.store.get("import_until")
        if (until is None or not self.store.get("import_active")
                or self.store.get("happy_hour_import_active")
                or self.store.get("cheap_window_import_active")):
            return False
        now_utc = now_utc or datetime.now(timezone.utc)
        if now_utc < until:
            return False
        soc = float(self.latest_inverter_data.get("batterySoc", 0.0) or 0.0)
        target = float(self.store.get("import_target_soc", 0.0) or 0.0)
        self.store["import_active"]     = False
        self.store["import_target_soc"] = 0.0
        self.store["import_until"]      = None
        handed_back = bool(self.modbus and self.modbus.connected
                           and self.modbus.set_self_consumption())
        if not handed_back:
            log("[Manager] Hand-back to Self Consumption at the end of the cheap window "
                "was NOT confirmed - retrying on the next tick", level="WARNING")
            self.store["vpp_handback_pending"] = True
        self._restore_import_cutoff()
        log(f"[Manager] Grid import stopped: its cheap window closed at "
            f"{_local_time(until)} with the battery at {soc:.0f}% of a {target:.0f}% target")
        return True

    # 5.157.1: how long a charge may go without the battery's level rising, how long that
    # level is then taken for full, and the lowest one that is.
    IMPORT_STALL_S      = 30 * 60
    CHARGE_STALLED_S    = 24 * 3600
    CHARGE_STALLED_FULL = 90.0

    def _import_has_stalled(self, soc):
        """True when a running charge has all but stopped raising the level for half an hour.

        A charge used to end only at its target, so a battery that stopped taking one at
        96% of 98% kept the house on the grid, on Agile through the 4pm peak. Not on Flux,
        whose charges all have an end of their own, nor with an unknown tariff.
        """
        now = time.time()
        if (not (self.modbus and self.modbus.connected) or not soc
                or self._build_tariff_data().tariff_key not in (
                    TARIFF_AGILE, TARIFF_TRACKER, TARIFF_FLEXIBLE,
                    TARIFF_GO, TARIFF_IGO, TARIFF_IFLUX)):
            self.store["import_rise"] = None
            return False
        level, since, seen = self.store.get("import_rise") or (0.0, now, now)
        # A gap in the readings says nothing about the battery: start the clock again. Near
        # full a trickle is a stop too: half a per cent in half an hour is about 350 W.
        step = 0.49 if soc >= self.CHARGE_STALLED_FULL else 0.09
        if soc >= level + step or now - seen > 300:
            level, since = soc, now
        self.store["import_rise"] = (level, since, now)
        return now - since >= self.IMPORT_STALL_S

    def _stop_stalled_import(self, soc):
        """End a charge that the battery has stopped taking. The manager plans again."""
        target = float(self.store.get("import_target_soc") or 0.0)
        # A level that has fallen is a fault, not a full battery.
        level  = (self.store.get("import_rise") or (soc,))[0]
        full   = soc >= self.CHARGE_STALLED_FULL and soc >= level - 0.2
        if full:
            self.store["charge_stalled"] = (soc, time.time())
        self._hand_back_confirmed("the end of a charge that had stopped rising")
        self._restore_import_cutoff()
        self.store["import_active"]     = False
        self.store["import_target_soc"] = 0.0
        self.store["import_until"]      = None
        self.store["import_rise"]       = None
        today  = _local_today_str()
        repeat = self.store.get("import_stall_warned") == today
        if not full:
            self.store["import_stall_warned"] = today
        log(f"[Manager] Grid import stopped: the battery has stayed at about {soc:.1f}% for half "
            f"an hour, short of its {target:.0f}% target. "
            + ("It is taken as full there for a day" if full
               else "The manager will plan the charge again"),
            level="INFO" if full or repeat else "WARNING")

    def _charge_stalled_pct(self):
        """The level the battery is taken as full at after a stalled charge, or None."""
        level, when = self.store.get("charge_stalled") or (None, 0.0)
        if level is None:
            return None
        soc = float(self.latest_inverter_data.get("batterySoc", 0.0) or 0.0)
        if (time.time() - when > self.CHARGE_STALLED_S or soc > level + 0.5
                or self._build_tariff_data().tariff_key == TARIFF_FLUX):
            self.store["charge_stalled"] = None
            return None
        return level

    def _check_scheduled_import_impl(self):
        """Check if a scheduled import time has arrived."""
        scheduled = self.store.get("import_scheduled_time")
        if scheduled is None:
            return

        # v5.65.0: this runs from the tick, OUTSIDE the paused gate in
        # _evaluate_manager_impl — so a pause used to stop the manager deciding
        # while leaving it free to fire a queued 10 kW import. _disengage_to_safe_baseline
        # now cancels the schedule when pause is set, and this is the second lock
        # on the same door: whatever route set the flag, a paused manager drives
        # nothing. Left armed rather than cleared, so resuming keeps the schedule
        # the manager will re-emit anyway if it still wants it.
        if self.store.get("manager_paused", False):
            if not self.store.get("import_scheduled_paused_logged"):
                self.store["import_scheduled_paused_logged"] = True
                log("[Manager] Scheduled import held - manager is paused")
            return
        self.store["import_scheduled_paused_logged"] = False

        # v5.71.1: the same door, for a VPP window. This runs from the TICK, so it
        # fires on the clock alone — while the manager's own override (which returns
        # ACTION_VPP_EXPORT and would retract the schedule) only re-evaluates on the
        # 60-second cycle, and that retraction is skipped once an import is running.
        # A schedule armed for a time inside a window therefore fired mid-export:
        # Charge Grid First at up to inverterMaxKw, buying at the import rate through
        # the very hour we are being paid a premium to sell, with _verify_ems_registers
        # deliberately standing down for the duration so nothing corrected it.
        # Predbat reached the same conclusion from the planning side in #4520 — an
        # export event makes importing expensive by exactly the premium it forfeits.
        #
        # HELD, not cancelled: the battery still wants that charge, so the schedule
        # stays armed and fires once the window closes. PRE_CHARGING is included
        # because the plugin is already grid-charging to its own target there, and a
        # second charge command with its own cutoff would fight it. ANNOUNCED is NOT
        # included — that can be hours ahead, and charging before a window is the
        # arbitrage this plugin exists to do.
        _vpp_state = self.store.get("vpp_state", VPP_IDLE)
        if _vpp_state in (VPP_PRE_CHARGING, VPP_ACTIVE):
            if not self.store.get("import_scheduled_vpp_logged"):
                self.store["import_scheduled_vpp_logged"] = True
                log(f"[Manager] Scheduled import held - VPP window {_vpp_state} "
                    f"(importing now would forfeit the export premium). It will "
                    f"fire once the window closes.")
            return
        self.store["import_scheduled_vpp_logged"] = False

        now_utc = datetime.now(timezone.utc)
        # Normalise scheduled time to UTC if naive. A naive value here is local
        # wall-clock, so it needs localising (pytz) or stamping (zoneinfo) — the
        # one operation the two libraries spell differently, hence the shared
        # helper. It returns None only if no tz database exists at all; skip the
        # tick loudly rather than start an import at the wrong hour.
        if scheduled.tzinfo is None:
            localised = _london_localise(scheduled)
            if localised is None:
                _warn_no_tzdb()
                return
            scheduled = localised.astimezone(timezone.utc)

        if now_utc >= scheduled:
            # 5.115.0: the cheap window is the Flux controller's. The retraction in
            # _act_on_decision cannot run while Flux holds the inverter (from 2pm for
            # the peak), so a schedule queued earlier would otherwise still fire here
            # and push Flux aside, as it did at 02:01 on 26-Sep-2026.
            if self._flux_owns_cheap_window():
                log("[Manager] Scheduled import dropped - the Flux controller is "
                    "doing the cheap-window charge")
                self.store["import_scheduled_time"]   = None
                self.store["import_scheduled_logged"] = False
                self._forget_scheduled_import_attempts()
                return
            # 5.124.0: a cheap-window charge that a VPP hold pushed past the end of
            # the window no longer fires in the day. CliveS, 27-Sep-2026: the day
            # buys nothing but free hours and Axle cover.
            if self._scheduled_import_missed_its_window(now_utc):
                log("[Manager] Scheduled import dropped - its cheap window has closed, "
                    "and the house does not buy at the day rate")
                self.store["import_scheduled_time"]   = None
                self.store["import_scheduled_logged"] = False
                self._forget_scheduled_import_attempts()
                return
            # Review 06-12-2026: a fire that fails leaves the schedule armed, and
            # this runs on every 10 s tick. It used to log the start, stand Flux
            # down and send the charge again on each one. With the link down there
            # is nothing to send: say so once and wait, Flux untouched.
            if not (self.modbus and self.modbus.connected):
                if not self.store.get("import_scheduled_offline_logged"):
                    self.store["import_scheduled_offline_logged"] = True
                    log("[Manager] The scheduled grid import is due, but the inverter "
                        "is not answering. It will start when the link is back, if its "
                        "cheap window is still open.", level="WARNING")
                return
            self.store["import_scheduled_offline_logged"] = False
            # A refused charge is tried again once a minute, not every tick.
            if time.time() < float(self.store.get("import_scheduled_retry_at") or 0.0):
                return
            first_try = self.store.get("import_scheduled_fire_logged") != str(scheduled)
            if first_try:
                self.store["import_scheduled_fire_logged"] = str(scheduled)
                log("[Manager] Scheduled import window reached - starting import")
            # This path writes to the inverter straight from the tick, outside
            # the manager's evaluate, so it needs its own pre-emption: Flux lets
            # go before the charge command, not after it. Once per schedule, and
            # again only if Flux has taken the inverter back between two tries:
            # every pre-emption restarts Flux's five-minute stand-down.
            if first_try or self._flux_owns_control():
                self._flux_preempt("a scheduled grid import")
            # v5.65.0: `(target_soc or 100.0)` turned a target of 0.0 into a 100%
            # charge cutoff — and 0.0 is exactly what an intervening completed
            # import leaves behind. The backstop meant to STOP a runaway import
            # became permission for one. A missing/zero target is now the same
            # conservative default the .get() already uses, not "charge to full".
            target_soc = self.store.get("import_target_soc") or 12.0
            cutoff     = min(target_soc + 3.0, 100.0)
            # Power follows the configured inverter rating, as the START_IMPORT
            # branch already does — 10000 was right only on a 10 kW machine.
            power_w = int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000)
            if self.modbus and self._force_charge(power_w, cutoff):
                self.store["import_active"]      = True
                _note_export_stopped(self, self.store.get("export_active"))
                self.store["export_active"]      = False  # as START_IMPORT does
                self.store["import_target_soc"]  = target_soc
                self.store["import_until"]       = self._import_window_end_utc(now_utc)
                self.store["import_scheduled_time"] = None
                self.store["had_import_today"]   = True   # daily history flag
                self._forget_scheduled_import_attempts()
                self._note_day_rate_import()
                self._set_import_cutoff(cutoff)
                if _is_reserve_import(self.store.pop("import_scheduled_purpose", None)):
                    self._trigger_event("emergencyImportTriggered")
            else:
                self.store["import_scheduled_retry_at"] = (
                    time.time() + self.SCHEDULED_IMPORT_RETRY_S)
                if first_try:
                    log("[Manager] The inverter did not take the scheduled grid import. "
                        "Trying again once a minute until it starts or its cheap "
                        "window closes.", level="WARNING")

    # Review 06-12-2026: how long a refused scheduled import waits before it is
    # sent again. The tick is 10 s; a minute is still prompt for a charge that has
    # hours to run, and it is one log line and one stand-down, not six a minute.
    SCHEDULED_IMPORT_RETRY_S = 60

    def _forget_scheduled_import_attempts(self):
        """Clear the bookkeeping of a scheduled import that has started or been
        dropped, so the next schedule logs and waits for itself."""
        self.store["import_scheduled_retry_at"]       = 0.0
        self.store["import_scheduled_fire_logged"]    = None
        self.store["import_scheduled_offline_logged"] = False

    def _reassert_raised_floor(self):
        """Put a raised 40048 floor back ONCE after a restart (5.141.0).

        A VPP window or flood drain resumed after a restart keeps its flag, and
        _verify_ems_registers leaves a flagged floor to its owner. The owner wrote
        it once, before the restart, and shutdown now releases it, so without this
        the resumed drain would run down to the health floor. Retried on every
        verify pass until it is read back or written.
        """
        if self.store.get("vpp_cutoff_raised"):
            raised_pct, why = self._vpp_floor_pct(
                bool(self.store.get("vpp_is_daytime", False)))
            why = f"Axle window, {why}"
        elif self.store.get("flood_prev_target_soc"):
            raised_pct, why = self._absolute_cutoff_pct(), "flood prevention"
        else:
            self.store["raised_floor_unconfirmed"] = False
            return
        actual_pct = self.modbus.read_discharge_cutoff()
        if actual_pct is not None and abs(actual_pct - raised_pct) <= 0.5:
            self.store["raised_floor_unconfirmed"] = False
        elif self.modbus.set_discharge_cutoff(raised_pct):
            self.store["raised_floor_unconfirmed"] = False
            log(f"[Verify] Discharge cutoff restored to {raised_pct:.0f}% after the "
                f"restart ({why})")

    def _disengage_to_safe_baseline(self, reason):
        """Return the inverter to the safe self-consumption baseline AND release any
        raised discharge-cutoff floor (flood-prevention / storm / VPP), standing
        down any in-flight VPP export.

        Used by both prepare_to_sleep() and pause.  set_self_consumption() clears
        the forced MODE and the charge/discharge LIMIT registers, but NOT the
        discharge-cutoff SOC register — so a cutoff left raised (e.g. a 30% flood
        pre-drain target, or a VPP pre-charge floor) would lock the battery above
        that SOC for the whole hands-off period and force grid import, defeating the
        self-sufficiency KPI under a 'safe' label.  This helper resets the cutoff to
        the health floor and clears the raised-floor flags so the manager re-evaluates
        cleanly on wake/resume.  Best-effort; never raises (a hands-off transition
        must always complete).
        """
        # 0. 5.141.0: a free Happy Hour records what it banked so far, through its
        #    own end (which also hands back and restores the charge cutoff).
        if self.store.get("happy_hour_import_active"):
            try:
                self._end_happy_hour_import(f"{reason.lower()} stopped it")
            except Exception as exc:
                log(f"[{reason}] Happy Hour stand-down failed: {exc}", level="WARNING")
        # 1. Stand down any VPP engagement first.  For an ACTIVE window _end_vpp_export
        #    already restores the cutoff + records the wrap-up; earlier states just drop
        #    back to IDLE so a later resume/wake re-detects the window if it's still open.
        vpp_state = self.store.get("vpp_state", VPP_IDLE)
        if vpp_state == VPP_ACTIVE:
            try:
                self._end_vpp_export(datetime.now(timezone.utc),
                                     self.store.get("vpp_event"))
            except Exception as exc:
                log(f"[{reason}] VPP stand-down failed: {exc}", level="WARNING")
        elif vpp_state != VPP_IDLE:
            self.store["vpp_event"]  = None
            self.store["vpp_active"] = False
            self._vpp_transition(VPP_IDLE)
        # 2. Safe baseline mode + reset the discharge cutoff to the health floor.
        #    Review 06-12-2026: the answer is kept. A refused write, or a pause
        #    with the inverter offline, used to pass as done; see step 5.
        handed_back = False
        if self.modbus and self.modbus.connected:
            try:
                handed_back = bool(self.modbus.set_self_consumption())
            except Exception as exc:
                log(f"[{reason}] set_self_consumption failed: {exc}", level="WARNING")
            try:
                # Clear the raised floors FIRST: releasing them is the whole point
                # of this path, and reading the policy floor while they are still
                # set would hand back the very floor being released.
                self._set_flood_prev_target(None)
                self.store["vpp_cutoff_raised"] = False
                floor = self._write_policy_floors()
                log(f"[{reason}] Discharge cutoff reset to {floor:.0f}% (policy floor)")
            except Exception as exc:
                log(f"[{reason}] discharge-cutoff reset failed: {exc}", level="WARNING")
            try:
                if self.store.get("import_charge_cutoff_pct"):
                    self.modbus.set_charge_cutoff(100.0)
                    log(f"[{reason}] Charge cutoff restored to 100% (import backstop released)")
            except Exception as exc:
                log(f"[{reason}] charge-cutoff reset failed: {exc}", level="WARNING")
        # 3. Clear the raised-floor flags so _verify_ems_registers manages the cutoff
        #    again on the next evaluate (it defers while flood/VPP floors are flagged).
        self._set_flood_prev_target(None)
        self._set_import_cutoff(None)
        self.store["vpp_cutoff_raised"] = False
        self.store["import_active"]     = False
        was_exporting = bool(self.store.get("export_active"))
        self.store["export_active"]     = False
        self.store["import_until"]      = None
        _note_export_stopped(self, was_exporting)
        # 3b. 5.141.0: and the three feature flags. Left set, a resume or wake
        #     inside the window found its own flag and never drove again: a free
        #     Happy Hour or the overnight cheap-window charge did not restart, and
        #     a Saving Session "owned" the registers while exporting nothing. The
        #     Happy Hour's free kWh so far were recorded in step 0.
        self.store["happy_hour_import_active"]     = False
        self.store["happy_hour_anchor_kwh"]        = None
        self.store["cheap_window_import_active"]   = False
        if self.store.get("saving_session_export_active"):
            self.store["saving_session_export_active"] = False
            self.store["vpp_export_submode"]           = None
        # 4. Cancel any QUEUED import (v5.65.0). _check_scheduled_import runs on
        #    the tick regardless of pause — it sits outside the paused gate — so a
        #    schedule armed before the pause fired anyway: a full-power grid import
        #    at 00:05 with the device reading "Paused", left in Charge Grid First
        #    with a raised charge cutoff for the rest of the hands-off period.
        #    Pause and sleep both mean "stop driving the inverter", and that has to
        #    include the drive we had queued.
        if self.store.get("import_scheduled_time") is not None:
            log(f"[{reason}] Cancelled the queued grid import that was due at "
                f"{_local_time(self.store['import_scheduled_time'])}")
            self.store["import_scheduled_time"]   = None
            self.store["import_scheduled_logged"] = False
        # 5. Review 06-12-2026: a hand-back that did not land is owed. The flags
        #    above are cleared either way, so without this nothing would write
        #    Self Consumption again while paused (the manager's own pass is gated)
        #    and a forced export or import ran on under a "Paused" label. Set
        #    AFTER the flags are cleared, because _retry_vpp_handback stands down
        #    while import_active or export_active is set; it runs on every 10 s
        #    tick, paused or not, and stops at the first confirmed write.
        if handed_back:
            self.store["vpp_handback_pending"] = False
            self.store["handback_floors_owed"] = False
        else:
            self.store["vpp_handback_pending"] = True
            # Step 2 never ran, or ran against an inverter that refused: the
            # discharge floors and the charge ceiling it resets are owed too, and
            # the retry writes them once behind the confirmed Self Consumption.
            self.store["handback_floors_owed"] = True
            log(f"[{reason}] Hand-back to Self Consumption was NOT confirmed "
                f"({'the inverter refused the write' if (self.modbus and self.modbus.connected) else 'Modbus is offline'}) "
                f"- retrying on every tick until it lands", level="WARNING")

    # ---- the one owner of the hardware discharge floor --------------------

    def _policy_discharge_floor_pct(self, dispatch_event=None):
        """The lowest SOC policy lets a GRID-TIED discharge reach, whoever is driving.

        Since 17-Sep-2026 this is written to the BACKUP RESERVE (40046), not the
        absolute cutoff (40048): see _absolute_cutoff_pct. Every writer reads
        this: the manager's verify pass, the export teardown, the flood-prevention
        reset, the VPP floor and restore, the pause/sleep disengage, and the Flux
        release baseline. Before this
        existed each of them wrote `batteryHealthCutoff` directly, so the moment
        Flux handed back, the verify pass pulled the hardware floor to 1% and the
        agreed 20% reserve lasted less than a minute.

        Highest of: the health floor, a live flood-prevention target, and — only
        while the Flux strategy is armed — the Flux reserve, plus (5.125.2: only
        while a dispatch is being served) the energy promised to OTHER events. Storm is NOT here: it raises a
        software dawn target, never this register, and a storm floor written to
        hardware is one nothing would ever lower.
        """
        health = _as_float(self.pluginPrefs.get("batteryHealthCutoff"), 1.0)

        # THE ONE CASE WHERE THIS FLOOR GOES DOWN RATHER THAN UP.
        #
        # Register 40048 is the GLOBAL discharge cutoff: the inverter honours it
        # off-grid as well as on, so a 20% floor written for economic reasons
        # locks a fifth of the pack away during the very power cut the reserve
        # exists for. The house would go dark with 7 kWh in the battery.
        #
        # Backup reserve is 40046's job — a separate register, set to 20% here —
        # and that one is about WITHHOLDING energy while the grid is up. This one
        # is an absolute limit, so during a verified outage it drops to the health
        # floor and the emergency is allowed to spend the reserve. Nothing
        # economic may raise it back: neither a flood-prevention pre-drain target
        # nor the Flux reserve is worth anything in a blackout.
        if self._grid_outage_active():
            return round(max(0.0, min(100.0, health)), 1)

        floor = health
        flood = self.store.get("flood_prev_target_soc")
        if flood:
            floor = max(floor, float(flood))
        if self._flux_armed():
            floor = max(floor, self._flux_reserve_floor_pct(dispatch_event=dispatch_event))
        return round(max(0.0, min(100.0, floor)), 1)

    def _absolute_cutoff_pct(self):
        """What register 40048 holds: the health floor, or a flood pre-drain target.

        40048 applies OFF-grid as well as on, and nothing can release it while the
        host is out of touch with the inverter. So no economic reserve lives here
        any more — the Flux reserve and event commitments go on the backup reserve
        (40046), which stops grid-tied discharge just the same but steps aside in
        a power cut. VPP's own dispatch floor is set separately by the VPP code.
        """
        health = _as_float(self.pluginPrefs.get("batteryHealthCutoff"), 1.0)
        if self._grid_outage_active():
            return round(max(0.0, min(100.0, health)), 1)
        floor = health
        flood = self.store.get("flood_prev_target_soc")
        if flood:
            floor = max(floor, float(flood))
        return round(max(0.0, min(100.0, floor)), 1)

    def _write_policy_floors(self, dispatch_event=None):
        """Write both floors: 40048 = absolute cutoff, 40046 = policy reserve.

        Returns the 40048 value written, for the caller's log line.
        """
        cutoff = self._absolute_cutoff_pct()
        self.modbus.set_discharge_cutoff(cutoff)
        if self._owns_backup_reserve():
            self._set_backup_reserve(
                self._policy_discharge_floor_pct(dispatch_event=dispatch_event))
        return cutoff

    def _recent_flux_cheap_charge(self):
        """Recognise only the short handover of our own measured cheap-window plan."""
        decision = self.store.get("flux_decision")
        if (not FLUX_AVAILABLE or decision is None
                or decision.mode != _flux_strategy.MODE_CHARGE
                or decision.decision_at is None):
            return False
        now = datetime.now(timezone.utc)
        age = (now - decision.decision_at).total_seconds()
        return (0 <= age <= 120
                and _flux_strategy.in_window(
                    decision.decision_at, _london_tz(),
                    _flux_strategy.FLUX_CHEAP_START, _flux_strategy.FLUX_CHEAP_END))

    def _note_day_rate_import(self):
        """Record that a grid import began OUTSIDE the Flux cheap window today.

        v5.114.0 (CliveS, 26-Sep-2026): energy bought at the day rate is never sold
        back in the 4pm-7pm window — 24.4p in, 27.7p out, and the round trip plus
        wear eats the difference. Flux reads this and stands its peak export down
        for the rest of the day. Persisted to pluginPrefs as a local DATE, so a
        restart mid-afternoon cannot forget it and midnight clears it by itself.
        Review 06-12-2026 (finding 88): the preferences are written to disk at
        once. They used to reach it only at a clean stop, so a crash or a forced
        kill before 4pm forgot the mark and Flux sold the day-rate energy.
        A cheap-window import (and a free Happy Hour, which never comes through
        here) leaves it alone: buying at 14.6p to sell at 27.7p is the trade.
        """
        if not FLUX_AVAILABLE:
            return
        try:
            now = datetime.now(timezone.utc)
            if _flux_strategy.in_window(now, _london_tz(), _flux_strategy.FLUX_CHEAP_START,
                                        _flux_strategy.FLUX_CHEAP_END):
                return
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Flux] cheap-window check failed: {exc!r}")
            return
        today = _local_today_str()
        if self.pluginPrefs.get("dayRateImportDate", "") != today:
            self.pluginPrefs["dayRateImportDate"] = today
            _save_prefs_now(self, "Today's day-rate import mark")
            if self._flux_armed():
                log("[Flux] Bought from the grid at the day rate, so nothing will be "
                    "exported in the 4pm to 7pm peak today. Selling day-rate energy "
                    "back at the peak price loses money once charging losses and wear "
                    "are counted")

    def _day_rate_import_today(self):
        return self.pluginPrefs.get("dayRateImportDate", "") == _local_today_str()
