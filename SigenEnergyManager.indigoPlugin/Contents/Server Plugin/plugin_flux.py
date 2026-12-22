#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_flux.py
# Description: The Flux controller methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The Flux controller methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 1 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(FluxMixin, globals()) right
after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_flux.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class FluxMixin:
    # ================================================================
    # Octopus Flux supervisor (DRAFT — off by default)
    # ================================================================
    #
    #   flux_strategy.plan()  decides (pure, stdlib, no clock of its own)
    #   this section          builds its inputs from live state, decides WHO owns
    #                         the inverter, leases a decision to the executor
    #   flux_execution        holds the durable claim, writes and verifies
    #
    # TWO RULES ABOVE ALL OTHERS:
    #
    #   1. While Flux owns the inverter, the existing manager's verify and act
    #      passes do not run. Two owners writing the same four registers a minute
    #      apart is an argument, not a supervisor.
    #   2. The hardware discharge floor has ONE owner across the whole day —
    #      _policy_discharge_floor_pct. Flux releasing the inverter must not mean
    #      releasing the reserve, and every writer of register 40048 reads that
    #      one function.

    def _flux_enabled(self):
        """True only when both switches are on and both modules loaded.

        `fluxEnabled` is "I want this"; `fluxCommissioned` is "the behaviour in
        the activation checklist has been proven on this inverter". A feature
        switch alone would let an untested hand-back reach a live battery.
        """
        if not FLUX_AVAILABLE:
            return False
        return (_as_bool(self.pluginPrefs.get("fluxEnabled", False))
                and _as_bool(self.pluginPrefs.get("fluxCommissioned", False)))

    def _flux_peak_now(self):
        """True while the Flux strategy is armed and the 16:00-19:00 peak is open."""
        if not self._flux_armed():
            return False
        try:
            return bool(_flux_strategy.in_window(
                datetime.now(timezone.utc), _london_tz(),
                _flux_strategy.FLUX_PEAK_START, _flux_strategy.FLUX_PEAK_END))
        except Exception:                                    # noqa: BLE001
            return False

    def _flux_armed(self):
        """True when the strategy is on, whether or not it holds the inverter.

        The reserve floor applies all day once armed — including the hours Flux
        deliberately hands back — so this, not _flux_enabled, is what the policy
        floor asks.
        """
        return self._flux_enabled()

    def _flux_journal_path(self):
        return os.path.join(self.data_dir, "flux_claim.json")

    def _flux_reserve_floor_pct(self, dispatch_event=None):
        """Flux's own floor: the flat reserve, plus other events' energy DURING a dispatch.

        5.125.2: committed energy is added ONLY while a dispatch is being served
        (an Axle pre-charge or window, or a Saving Session export), so that one
        event cannot sell what a later one was promised. Until then this floor
        rose the moment an event was announced and stayed up all day: on
        28-Sep-2026 it went to 31.8% at 05:00 for a 6pm Axle event, and the house
        imported from 07:00 with the battery idle at 32%, although the planner
        expected the sun to refill it by the evening. CliveS, 27-Sep-2026: "at no
        point during the day should the battery be stopped". An announced event
        is now covered by flux_strategy.event_cover (a top-up bought only if the
        battery would otherwise reach it short) and by the 02:00-05:00 charge,
        and the peak export still keeps it out of what it sells.
        Household demand is never in this floor: the house must be able to eat
        its own evening (flux_strategy.household_floor_pct).
        """
        reserve = _flux_reserve_pct(self)
        capacity = _as_float(self.pluginPrefs.get("batteryCapacityKwh"), 35.04)
        eff      = max(0.01, _as_float(self.pluginPrefs.get("batteryEfficiency"), 94.0) / 100.0)
        try:
            now   = datetime.now(timezone.utc)
            until = _flux_strategy.next_cheap_start(now, _london_tz())
            # THE DISPATCH BEING SERVED IS NOT RESERVED AGAINST ITSELF. The VPP
            # code sets this register once, at PRE_CHARGING — thirty minutes
            # before the window — and does not touch it again. So a floor that
            # includes the event's own allocation at that moment blocks the whole
            # dispatch, and nothing later corrects it. Excluded in both phases;
            # every OTHER commitment still counts, because those really are
            # energy that must survive this window.
            dispatched = self._flux_dispatch_event_ids()
            # Pre-charge writes the cutoff BEFORE changing ANNOUNCED to
            # PRE_CHARGING. The caller explicitly identifies that dispatch.
            if dispatch_event is not None:
                dispatched.add(str(dispatch_event.get("id") or "axle"))
            if not dispatched:
                # Nobody is exporting for an event, so nothing can sell a later
                # event's energy: the house runs on the battery down to the reserve.
                return round(min(100.0, max(0.0, reserve)), 1)
            commitments = tuple(c for c in self._flux_commitments() if c.kind == "export")
            serving = tuple(c for c in commitments if c.event_id in dispatched)
            # Union(all) minus union(serving) leaves only energy not supplied by
            # this dispatch, including a later tail of an overlapping session.
            committed = max(0.0,
                _flux_strategy.commitment_energy_kwh(commitments, now, until)
                - _flux_strategy.commitment_energy_kwh(serving, now, until))
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Flux] commitment floor unavailable: {exc!r}")
            committed = 0.0
        if committed > 0 and capacity > 0:
            reserve += (committed / (eff ** 0.5)) / capacity * 100.0
        return round(min(100.0, max(0.0, reserve)), 1)

    def _flux_dispatch_event_ids(self):
        """Event ids whose energy is being spent RIGHT NOW by their own owner.

        An owner driving a window manages that window's energy itself, including
        the floor it sets for it. Reserving the same kWh again on top is how a
        reservation comes to block the dispatch it was made for.

        Pre-charge counts: it is the moment the VPP writes the discharge
        cutoff for this event. Not when it left that to a running Flux sale —
        the sale is still holding this event's energy back, and must go on doing
        so until the window takes over. A window the sale carries stays in the floor
        too: what it has left to export falls with the clock.
        """
        ids = set()
        if (self.store.get("vpp_state", VPP_IDLE) in (VPP_PRE_CHARGING, VPP_ACTIVE)
                and not self._vpp_shares_flux()):
            event = self.store.get("vpp_event") or {}
            ids.add(str(event.get("id") or "axle"))
        if self.store.get("saving_session_export_active"):
            window = self._saving_session_window() or {}
            ids.add(str(window.get("id") or "session"))
        return ids

    def _flux_planner_floor_pct(self, power_cut=True):
        """The floor the PLANNER may rely on. Adds storm and power-cut policy.

        `power_cut` False leaves the power cut out, for the plan ahead, which knows
        when that ends (_forward_plan_hold). Every decision takes it in.

        Storm belongs here and not in the hardware floor: holding more back than
        needed is always safe in a plan, and a storm stands Flux down anyway.
        """
        floor = _as_float(self.pluginPrefs.get("batteryHealthCutoff"), 1.0)
        flood = self.store.get("flood_prev_target_soc")
        if flood:
            floor = max(floor, float(flood))
        storm_level = str(self.store.get("storm_level", "none") or "none")
        if storm_level in ("amber", "red"):
            floor = max(floor, STORM_SOC_AMBER)
        elif storm_level == "yellow":
            floor = max(floor, STORM_SOC_YELLOW)
        if power_cut and self._power_cut_window_active():
            floor = max(floor, POWER_CUT_LOCKOUT_MIN_SOC_PCT)
        return round(min(100.0, max(0.0, floor)), 1)

    def _flux_baseline(self):
        """What the executor restores on release.

        The discharge floor is the policy floor, so a release does not drop the
        reserve. The charge ceiling follows any import in flight, so a hand-back
        mid-import does not cap it short of its target.
        """
        inv_max_w = int(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0) * 1000)
        ceiling   = self.store.get("import_charge_cutoff_pct") or 100.0
        return {
            "baseline_charge_w":             int(inv_max_w),
            "baseline_discharge_w":          int(inv_max_w),
            "baseline_charge_cutoff_pct":    round(min(100.0, float(ceiling)), 1),
            "baseline_discharge_cutoff_pct": self._policy_discharge_floor_pct(),
        }

    # ---- executor lifecycle ----------------------------------------------

    def _flux_recovery_pending(self):
        """True when a durable claim may still be on the inverter.

        Either this process holds one, or a journal from a previous run is on
        disk. Deliberately cheap and side-effect free: it is read on the startup
        path, before anything has been reconciled, and it must not itself write
        or build anything. A missing journal and no executor is the ordinary
        case for every install that has never armed Flux, and answers False.
        """
        ex = getattr(self, "flux_executor", None)
        if ex is not None and ex.owns_control:
            return True
        if not FLUX_AVAILABLE:
            return False
        try:
            return os.path.exists(self._flux_journal_path())
        except Exception:                              # noqa: BLE001
            return False

    def _flux_journal_says_clear(self):
        """True only when the journal on disk reads as a valid, CLEAR claim record.

        5.112.2, for the startup log's level alone. Clear means version 1 with
        `owns`, `pending` and `supervisor_owned` all exactly False. Anything else —
        a live claim, a missing or unreadable file, an unknown version — is False,
        so the doubtful case keeps its WARNING. Never used to decide what the
        plugin DOES: the executor reconciles regardless, by design.
        """
        try:
            with open(self._flux_journal_path(), "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError, TypeError):
            return False
        return (isinstance(data, dict) and data.get("version") == 1
                and data.get("owns") is False and data.get("pending") is False
                and data.get("supervisor_owned") is False)

    def _flux_rebind_driver(self):
        """Point an existing executor at the CURRENT Modbus driver.

        `_init_modules` replaces `self.modbus` on every preference save, so an
        executor built earlier keeps an adapter wrapping the disconnected old
        driver. The claim is durable and survives the swap; the socket does not.
        Re-binding preserves the claim and the obligation to reconcile it, which
        rebuilding the executor would not — a new one starts from the journal
        and would have to re-derive what this one already knows.
        """
        ex = getattr(self, "flux_executor", None)
        if ex is None or self.modbus is None or not FLUX_AVAILABLE:
            return
        try:
            adapter = _FluxRawDriver(self.modbus, self.pluginPrefs,
                                    on_backup_written=self._note_backup_written)
            # Prove the adapter answers before handing it over. The constructor
            # only stores two references, so a broken one fails at the first
            # WRITE otherwise — which is the worst moment to find out.
            int(adapter.inverter_max_w)
            ex.rebind(adapter)
            log("[Flux] The inverter connection was rebuilt; the outstanding claim "
                "has been re-bound to the new one and still needs reconciling.")
        except Exception as exc:                       # noqa: BLE001
            log(f"[Flux] Could not re-bind the claim to the new inverter "
                f"connection ({exc!r}) - dropping the executor so the next tick "
                f"rebuilds it from the journal.", level="WARNING")
            self.flux_executor = None

    def _flux_ensure_executor(self, allow_create=True):
        """The executor, built lazily, with its baseline kept current.

        `allow_create=False` is used by the disabled path: it will adopt an
        executor that already exists but will not build one for trading.
        """
        if self.modbus is None or not FLUX_AVAILABLE:
            return None
        if getattr(self, "flux_executor", None) is None:
            if not allow_create:
                return None
            try:
                self.flux_executor = _FluxExecutor(
                    _FluxRawDriver(self.modbus, self.pluginPrefs,
                                    on_backup_written=self._note_backup_written),
                    self._flux_journal_path(),
                    **self._flux_baseline())
                log("[Flux] Supervisor armed. It takes control only inside the Flux "
                    "windows, and only when every input it needs is present and fresh.")
            except Exception as exc:
                log(f"[Flux] Supervisor could not be armed: {exc!r}. The strategy "
                    f"stays off and the existing manager keeps the inverter.",
                    level="ERROR")
                self.flux_executor = None
                return None
        else:
            self._flux_refresh_baseline(self.flux_executor)
        return self.flux_executor

    def _flux_refresh_baseline(self, ex):
        """Give the executor the settings it restores on a hand-back. True if taken.

        Review 06-12-2026: a refusal was a DEBUG line, here and before a release,
        so an executor that went on restoring an out-of-date floor or ceiling left
        nothing in the log to explain it. Now a WARNING, once per distinct refusal
        (this runs on every 10 s tick), and one line when it clears.
        """
        try:
            ex.configure_baseline(**self._flux_baseline())
        except self.StopThread:
            raise
        except Exception as exc:                        # noqa: BLE001
            text = str(exc) or type(exc).__name__
            if self.store.get("flux_baseline_refused") != text:
                self.store["flux_baseline_refused"] = text
                log(f"[Flux] The settings Flux puts back on the inverter when it lets "
                    f"go could not be brought up to date ({text}). Until this clears, "
                    f"a hand-back restores the earlier floor and limits, and the "
                    f"manager's own check then corrects them.", level="WARNING")
            return False
        if self.store.get("flux_baseline_refused"):
            self.store["flux_baseline_refused"] = ""
            log("[Flux] The settings Flux puts back on the inverter when it lets go "
                "are up to date again.")
        return True

    def _flux_sale_running(self):
        """True while the Flux executor holds the inverter for the 4pm-7pm sale."""
        if _flux_strategy is None or not self._flux_owns_control() or not self._flux_peak_now():
            return False
        decision = self.store.get("flux_decision")
        return getattr(decision, "mode", "") == _flux_strategy.MODE_EXPORT

    def _flux_sale_at_the_cap(self):
        """True while the peak sale is confirmed on the inverter and the meter agrees.

        An unknown meter reading is False: the driver is what runs without this
        answer, and a paid window has to be exported by somebody.
        """
        decision = self.store.get("flux_decision")
        if (_flux_strategy is None or not self._flux_owns_control()
                or getattr(decision, "mode", None) != _flux_strategy.MODE_EXPORT
                or self.store.get("flux_last_result") != "applied"):
            return False
        grid_w = (self.latest_inverter_data or {}).get("gridPowerWatts")
        if grid_w is None:
            return False
        limit_w = _max_export_kw(self) * 1000.0
        return -float(grid_w) >= limit_w * VPP_CARRY_MIN_EXPORT_FRACTION

    def _flux_sale_can_carry(self, event):
        """Should the running sale export this Axle window, with nothing changed?

        CliveS, 2-Nov-2026. Axle settle on the meter, and the sale already has the
        meter at the cap. Taking the inverter off it for an event cost 30 s at
        16:58 that day, and 10 minutes 45 seconds of the peak afterwards.

        Asked once, at T-2min, so a 4pm start or a sale that is not running goes to
        the driver exactly as an evening window does. _vpp_watch_carried_window
        covers the sale stopping after that.
        """
        return self._vpp_event_inside_peak(event) and self._flux_sale_at_the_cap()

    def _flux_owns_control(self):
        """True while the executor holds the claim. Asked of the executor, never
        of a local flag — it is the thing that knows whether a write landed."""
        ex = getattr(self, "flux_executor", None)
        return bool(ex is not None and ex.owns_control)

    # ---- priority ---------------------------------------------------------

    def _flux_other_owner(self):
        """Name the owner that outranks Flux, or "". All of them write the same
        four registers, and all of them are older and worth more than a trade."""
        if self._grid_outage_active():
            # First, and above everything. The supervisor tick runs before the
            # manager in _tick, so releasing here is what puts the claim down
            # BEFORE the manager's verify pass writes the lowered floor.
            return "the grid is down and the house is running on the battery"
        if self.store.get("manager_paused", False):
            return "the manager is paused"
        if self.store.get("flux_manual_preempt"):
            return str(self.store["flux_manual_preempt"])
        # ANNOUNCED is not an owner. An announced window is a commitment — the
        # planner reserves its energy and the cheap window is where that energy
        # gets bought. Standing Flux down at announcement would block the very
        # charge that funds the dispatch. Ownership starts when the VPP code
        # begins writing, which is pre-charge — or, when pre-charge found the
        # peak sale running and left it alone (5.127.1), the window itself, unless
        # the sale is carrying that too (5.144.0).
        _vpp = self.store.get("vpp_state", VPP_IDLE)
        if _vpp not in (VPP_IDLE, VPP_ANNOUNCED) and not self._vpp_shares_flux():
            return f"an Axle VPP window ({_vpp})"
        if self.store.get("saving_session_export_active"):
            return "an Octopus Saving Session"
        # The WINDOW, not only the flag (v5.112.0). The flag is set by
        # _act_on_decision, which never runs while Flux holds the inverter — and
        # Flux holds it from 2pm for the 4pm peak. So a 2pm-3pm free hour met a
        # Flux claim that nothing ever pre-empted, and the import never started.
        # A booked free hour is live from its first second whether or not the
        # manager has managed to act on it yet.
        if self.store.get("happy_hour_import_active") or self._happy_hour_window():
            return "a Happy Hour free import"
        if self.store.get("event_cover_active"):
            # 5.124.0: an Axle event the battery cannot cover alone. The manager
            # buys the gap, so Flux must let go even in the peak.
            return "an Axle event needs a grid top-up"
        if self.store.get("import_active") and not self._cheap_window_import_holding():
            # 5.130.0: a cheap-window charge that has reached its level is only
            # holding it, and Flux may take the window back from a hold.
            return "the manager has a grid import in flight"
        if self.store.get("export_active"):
            return "the manager has an export in flight"
        if self.store.get("solar_overflow_active") and not self._flux_peak_now():
            # NOT an owner inside the peak window (v5.109.5, found live 17-Sep-2026:
            # an overflow export started at 14:24 held Flux off for the whole
            # 16:00 peak, silently, with the battery at 96%). The Flux export mode
            # sends PV first anyway, so standing overflow down in the peak loses
            # nothing and lets the battery's spare energy sell at the peak price.
            return FLUX_OWNER_PRE_PEAK_OVERFLOW
        if self.store.get("flood_prev_target_soc"):
            return "flood prevention is holding a discharge floor"
        if self._power_cut_window_active():
            return FLUX_OWNER_POWER_CUT
        if _storm_level_active(self.store.get("storm_level")) and not _flux_cheap_window_open():
            # 5.133.0: inside the cheap window a warning is the reason to charge, so Flux
            # keeps the inverter there. Outside it a storm still hands the inverter back.
            return f"{FLUX_OWNER_WARNING_PREFIX}{self.store.get('storm_level')})"
        return ""

    @staticmethod
    def _flux_owner_owes_no_stand_down(owner):
        """True for an owner that only asks Flux to wait and writes nothing itself.

        The stand-down exists so a writer (an import, an export, a paid window) has
        finished with the registers before Flux writes its own. Solar overflow before
        the peak and a weather warning outside the cheap window both end on the clock,
        at 4pm and 2am, exactly when Flux is wanted. 24-Nov-2026: a yellow ice warning
        re-stamped the stand-down every tick until 2am, Flux could not claim, the
        manager began its own charge to 71%, and Flux stood aside for that until
        4:21am. Anything that does write while a warning stands (an import, an export)
        is listed ahead of the warning in _flux_other_owner and starts the stand-down
        in its own name.
        """
        return (owner == FLUX_OWNER_PRE_PEAK_OVERFLOW
                or str(owner).startswith(FLUX_OWNER_WARNING_PREFIX))

    # ---- event commitments ------------------------------------------------

    def _flux_commitments(self):
        """Energy already promised to somebody else, as EventCommitments.

        An owner flag says "not now"; a commitment says "this many kWh, between
        these times". Flux needs both — a window announced for 18:00-19:00 has to
        be reserved from the moment it is announced, not when it starts, or the
        peak-window export sells the very kWh that window was going to need.

        Two sources, both read from caches the polls leave behind (no network on
        this path):
          * Axle — the VPP state machine's own event, while it is announced,
            pre-charging or active. Sized the way _compute_vpp_reserved_kwh sizes
            it: the DNO cap for the duration, because that is what the driver
            exports;
          * Octopus — joined Saving Sessions of the TURN_DOWN direction, which are
            the only ones earned by exporting, plus Happy Hour, which is an
            IMPORT commitment (free power, so leave room for it rather than
            energy).

        Event rewards are carried but never mixed with tariff prices: Axle pays
        for dispatch and Octopus pays points, and neither is the Flux export
        rate. Physical export is counted once; ordinary tariff revenue and a
        separately earned event payment are separate ledger entries.
        """
        if _flux_strategy is None:
            return ()
        out = []
        now = datetime.now(timezone.utc)
        export_kw = _max_export_kw(self)

        vpp_state = self.store.get("vpp_state", VPP_IDLE)
        event     = self.store.get("vpp_event") or {}
        if vpp_state in (VPP_ANNOUNCED, VPP_PRE_CHARGING, VPP_ACTIVE) and event:
            start = event.get("start_time")
            end   = event.get("end_time")
            direction = str(event.get("import_export", "export") or "export").lower()
            if start and end and end > now and direction == "export":
                hours = max(0.0, (end - start).total_seconds() / 3600.0)
                out.append(_flux_strategy.EventCommitment(
                    source="axle", kind="export", start=start, end=end,
                    energy_kwh=round(export_kw * hours, 3),
                    announced_at=self.store.get("vpp_announced_at"),
                    reward_p_per_kwh=None,
                    event_id=str(event.get("id") or "axle")))

        for window in (self.store.get("saving_sessions_windows") or []):
            try:
                start = datetime.fromisoformat(str(window["start"]))
                end   = datetime.fromisoformat(str(window["end"]))
            except (KeyError, TypeError, ValueError):
                continue
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            if end <= now:
                continue
            hours = max(0.0, (end - start).total_seconds() / 3600.0)
            direction = window.get("direction")
            if direction == SAVING_SESSION_TURN_DOWN and self._flux_armed():
                # 5.126.0: no energy is set aside for a session on Flux. Inside the
                # peak the ordinary sale exports through it; outside, nothing is
                # exported for it (see _saving_session_window).
                continue
            if direction == SAVING_SESSION_TURN_DOWN:
                out.append(_flux_strategy.EventCommitment(
                    source="octopus", kind="export", start=start, end=end,
                    energy_kwh=round(export_kw * hours, 3),
                    reward_p_per_kwh=None,
                    event_id=str(window.get("id") or "session")))
            elif direction == SAVING_SESSION_HAPPY_HOUR:
                # Free import: what it needs is EMPTY battery, not full. Since
                # v5.112.0 the planner acts on this — the overnight charge leaves
                # room for it — so it must only be offered when the manager will
                # really import through the window. With the import switched off
                # the free hour banks nothing, and a charge that left room for it
                # would simply leave the battery short.
                if not _as_bool(self.pluginPrefs.get("happyHourImport"), False):
                    continue
                inv_kw = _as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0)
                per_hour = min(inv_kw, HAPPY_HOUR_FAIR_USE_KWH)
                out.append(_flux_strategy.EventCommitment(
                    source="octopus", kind="import", start=start, end=end,
                    energy_kwh=round(per_hour * hours, 3),
                    event_id=str(window.get("id") or "happyhour")))
        return tuple(out)

    # ---- tariff ------------------------------------------------------------

    def _flux_tariff_verified(self):
        """(ok, why_not). Proof, from the account, fetched recently. Fails closed.

        Flux is a PAIRED tariff — the cheap overnight import is paid for by the
        peak export price — so an import agreement alone proves half of it.

        THE EVIDENCE MUST BE FRESH IN ITS OWN RIGHT. Both agreements come from a
        single account fetch carrying its own timestamp, because the earlier
        version could be kept alive indefinitely by something else succeeding:
        the rate refresh held the last good agreement when the account lookup
        returned nothing, and then stamped the PUBLIC prices as fresh. A house
        that had left Flux would have gone on trading it, on evidence nothing had
        re-checked since the day it was gathered.

        `get_current_tariff` is deliberately not consulted: it falls back to the
        last agreement in the list when none is current, which is right for a
        display and is not proof. A tariff override proves nothing either way.
        """
        evidence = self.store.get("flux_account_evidence") or {}
        if not evidence:
            return False, ("the account's agreements have not been read, so neither "
                           "side of the paired Flux tariff is proven")
        fetched_at = evidence.get("fetched_at")
        age = (time.time() - fetched_at) if (type(fetched_at) in (int, float)
                and math.isfinite(fetched_at) and fetched_at > 0) else None
        if age is None or age < 0 or age > FLUX_ACCOUNT_EVIDENCE_MAX_AGE_S:
            return False, ("the account's agreements have not been re-read recently "
                           "enough to prove what the house is on today")
        for side in ("import", "export"):
            valid_to = evidence.get(f"{side}_valid_to")
            if valid_to:
                try:
                    end = datetime.fromisoformat(str(valid_to).replace("Z", "+00:00"))
                    if end.tzinfo is None or end.timestamp() <= time.time():
                        return False, f"the account's {side} agreement has expired"
                except (TypeError, ValueError):
                    return False, f"the account's {side} agreement expiry is unreadable"
        imp = evidence.get("import") or {}
        exp = evidence.get("export") or {}
        if str(imp.get("tariff_key") or "") != TARIFF_FLUX:
            return False, (f"the account's import agreement is "
                           f"'{imp.get('tariff_key') or 'unreadable'}', not Flux")
        if str(exp.get("tariff_key") or "") != TARIFF_FLUX:
            return False, (f"the account's export agreement is "
                           f"'{exp.get('tariff_key') or 'unreadable'}', not the paired "
                           f"Flux export tariff")
        return True, ""

    # ---- export pricing (paired Flux is banded, not a flat 12p) -----------

    def _flux_import_band_p(self, when_utc=None):
        """The published Flux IMPORT price for a given moment, or None."""
        return self._flux_band_p("flux_import_slots", when_utc)

    def _flux_band_p(self, slots_key, when_utc=None):
        """The published price on one side of the pair for a moment, or None."""
        spans = self._flux_rate_spans(slots_key)
        when = when_utc or datetime.now(timezone.utc)
        for span in spans:
            if span.start <= when < span.end:
                return round(float(span.p), 4)
        return None

    def _flux_export_band_p(self, when_utc=None):
        """The published Flux EXPORT price for a given moment, or None.

        Read from the same account-verified schedule the planner trades on, so
        the price reported to the dashboards and written into the daily history
        is the price the account is actually paid.
        """
        if _flux_strategy is None:
            return None
        spans = self._flux_rate_spans("flux_export_slots")
        if not spans:
            return None
        when = when_utc or datetime.now(timezone.utc)
        for span in spans:
            if span.start <= when < span.end:
                return round(float(span.p), 4)
        return None

    def _flux_status_payload(self):
        """What the Flux controller is doing, for the dashboards (5.148.0).

        The manager's own decision reads "self consumption" while Flux holds
        the inverter, so a page that quoted it called a 2am grid charge solar
        charging. owns is whether Flux controls the inverter now; mode is its
        current instruction (charge, export, hold, supply_house) and is only
        given while it owns; status is the controller's own sentence."""
        out = {"owns": False, "mode": "", "status": str(self.store.get("flux_status") or ""),
               "standing_aside": str(self.store.get("flux_owner_reason") or "")}
        try:
            ex = getattr(self, "flux_executor", None)
            out["owns"] = bool(ex is not None and ex.owns_control)
            dec = self.store.get("flux_decision")
            if out["owns"] and dec is not None and getattr(dec, "owns", False):
                out["mode"] = str(getattr(dec, "mode", "") or "")
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Flux] status payload: {exc!r}")
        return out

    def _flux_planning_spans(self, key):
        """Spans for one side of the pair FOR PLANNING, the last published day carried
        forward where Octopus has not yet published as far as the other side (5.129.1).

        Planning only. The day's money (_banded_rate_for_day) and the price shown
        are still read from what Octopus actually published, so a carried price is
        never recorded as earned.

        1-Oct-2026: October's import prices were out, the export side stopped at
        midnight, and Flux planned nothing all day with a peak sale, a Saving Session
        and an Axle event due. CliveS: "if there are none, like no export prices then
        we use the existing figures until it is updated". Never both sides: if
        Octopus has published neither, nothing is carried and Flux waits.
        """
        spans = self._flux_rate_spans(key)
        other = "flux_export_slots" if key == "flux_import_slots" else "flux_import_slots"
        other_spans = self._flux_rate_spans(other)
        if _flux_strategy is None or not spans or not other_spans:
            return spans
        until = max(x.end for x in other_spans)
        try:
            carried, stopped = _flux_strategy.carry_forward_spans(spans, _london_tz(), until)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Flux] carry-forward failed: {exc!r}")
            return spans
        if stopped is not None:
            mark = f"{key}:{stopped.isoformat()}"
            if self.store.get("flux_carry_logged") != mark:
                self.store["flux_carry_logged"] = mark
                tz = _london_tz()
                last_day = [x for x in carried if x.start < stopped
                            and x.end > stopped - timedelta(days=1)]
                prices = sorted({round(float(x.p), 2) for x in last_day})
                side = self._FLUX_SIDE_NAMES.get(key, key)
                local = stopped.astimezone(tz)
                log(f"[Flux] Octopus has not published the Flux {side} prices beyond "
                    f"{local:%H:%M} on {local.day} {local:%B}. Using the last published "
                    f"day's {side} prices ({', '.join(f'{p}p' for p in prices)}) until "
                    f"it does.", level="WARNING")
        return carried

    def _flux_rate_spans(self, key):
        """Published spans for one side of the pair, from the store.

        The store, not latest_rates_data, because _refresh_octopus_rates rebuilds
        that dict wholesale every cycle and a Flux fetch that failed on a good
        cycle would silently drop the last known schedule.
        """
        return self._spans_from_slots(self.store.get(key) or [])

    # ---- observation -------------------------------------------------------

    def _flux_observation(self):
        """(flows_dict, observed_at) fresh enough to lease, or None.

        The executor refuses an observation older than ten seconds and this
        plugin's tiered read takes about seven on a ten-second poll, so the
        cached snapshot is routinely too old. Rather than surrender control every
        other tick, one direct read is taken when the cache has aged out. It also
        gives the house and PV figures the site-headroom sums need at the same
        instant as the SOC, which a cached snapshot cannot promise.
        """
        cached_at = float((self.latest_inverter_data or {}).get("_read_at") or 0.0)
        data      = self.latest_inverter_data or {}
        now       = time.time()
        keys      = ("batterySoc", "pvPowerWatts", "homePowerWatts", "gridPowerWatts")
        if cached_at and all(data.get(k) is not None for k in keys) \
                and 0 <= (now - cached_at) <= FLUX_OBSERVATION_MAX_AGE_S:
            return {k: float(data[k]) for k in keys}, cached_at
        if not (self.modbus and self.modbus.connected):
            return None
        fresh = self.modbus.read_power_flows()
        if not fresh:
            return None
        return ({"batterySoc":     float(fresh["batterySoc"]),
                 "pvPowerWatts":   float(fresh["pvPowerWatts"]),
                 "homePowerWatts": float(fresh["homePowerWatts"]),
                 "gridPowerWatts": float(fresh["gridPowerWatts"])},
                time.time())

    def _flux_pv_forecast(self, include_ahead=False, cover=False):
        """The solar forecast as the planner reads it, or None. One owner.

        Lifted out of _flux_inputs in v5.112.0 so the Weekend Happy Hour booking
        check reads the SAME forecast, with the same corrections, as the charge it
        is trying to shape. `include_ahead` adds the days after tomorrow (the
        booking check decides on a Thursday about a Sunday); those days carry the
        forecast's general correction, having no day of their own.
        """
        tz = _london_tz()
        fc = self.latest_forecast_data or {}
        try:
            buckets = {}
            if include_ahead:
                buckets.update(fc.get("_hourly_p50_ahead") or {})
            buckets.update(fc.get("_hourly_p50_today") or {})
            buckets.update(fc.get("_hourly_p50_tomorrow") or {})
            if not buckets:
                return None
            # PER-DAY factors. The forecast publishes one for today and one
            # for tomorrow and they differ — today has measured generation
            # behind it, tomorrow has none — so a single factor biases the
            # overnight charge by whatever the two disagree by.
            today_local = _london_today()
            # 5.125.3: TODAY also carries the day's measured tracking factor, the
            # one the manager already plans with (damped, 0.6-1.3). Without it the
            # Flux planner and the Axle cover believed the forecast all day: the
            # scenario simulator's "sunny forecast, dull day, Axle at 6pm" bought
            # too little cover and ran the battery out after the event. The factor
            # is 1.0 until enough of the day has been measured, and resets at
            # midnight, so the 02:00-05:00 charge is untouched.
            try:
                track = (self._cover_track_factor() if cover
                         else float(self.store.get("pv_track_factor", 1.0) or 1.0))
                if not math.isfinite(track) or track < 0 or (track == 0 and not cover):
                    track = 1.0
            except (TypeError, ValueError):
                track = 1.0
            return _flux_strategy.HourlyPvForecast(
                buckets, tz,
                bias=float(fc.get("biasFactor", 1.0) or 1.0),
                bias_by_date={
                    today_local: float(fc.get("biasFactorToday")
                                       or fc.get("biasFactor", 1.0) or 1.0) * track,
                    today_local + timedelta(days=1):
                        float(fc.get("biasFactorTomorrow")
                              or fc.get("biasFactor", 1.0) or 1.0),
                })
        except (ValueError, TypeError) as exc:
            self.logger.debug(f"[Flux] no usable solar forecast: {exc}")
            return None

    def _flux_owns_cheap_window(self):
        """Should the manager leave tomorrow's cheap-window charge to Flux? (5.115.0)

        Yes while Flux is armed on a Flux account — except inside the window itself,
        where it must be seen to be doing the job: its latest plan a charge or a
        hold, and nothing outranking it. Otherwise the manager's own import stays
        as the fallback, so a Flux that cannot plan (stale rates, an unverified
        account, a storm) never leaves tomorrow unbought.

        "Something outranks Flux" includes the manager's own import in flight, so an
        import already running is never talked out of finishing.
        """
        if not FLUX_AVAILABLE or not self._flux_armed():
            return False
        tariff_key = (self.latest_rates_data or {}).get("tariff_info", {}).get("tariff_key")
        if tariff_key != TARIFF_FLUX:
            return False
        try:
            in_cheap = _flux_strategy.in_window(
                datetime.now(timezone.utc), _london_tz(),
                _flux_strategy.FLUX_CHEAP_START, _flux_strategy.FLUX_CHARGE_END)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Flux] cheap-window check failed: {exc!r}")
            return False
        if not in_cheap:
            return True
        if self._flux_other_owner():
            return False
        # 5.130.0: a plan Flux is not yet allowed to apply (the stand-down after an
        # import) does not run the window, so the manager's hold stays until it can.
        # The short wait after a fault of the supervisor's own is looked past
        # (audit of batch D): Flux claims again within the minute, and the
        # manager's import started in that minute would then keep Flux out.
        if not (self._flux_owns_control() or self._flux_may_claim()
                or self._flux_claim_waits_only_on_a_fault()):
            return False
        if self.store.get("flux_refused"):
            return False                  # the executor would not run Flux's plan
        decision = self.store.get("flux_decision")
        return bool(decision is not None and getattr(decision, "mode", None)
                    in (_flux_strategy.MODE_CHARGE, _flux_strategy.MODE_HOLD))

    def _flux_site(self):
        """The battery and site limits as the planner reads them. One owner
        (v5.112.0): the Happy Hour booking check simulates with these too."""
        prefs = self.pluginPrefs
        inv_max_w = int(_as_float(prefs.get("inverterMaxKw"), 10.0) * 1000)
        import_limit_w = int(_as_float(prefs.get("fluxSiteImportLimitKw"),
                                       _as_float(prefs.get("inverterMaxKw"), 10.0)) * 1000)
        return _flux_strategy.FluxSite(
            capacity_kwh          = _as_float(prefs.get("batteryCapacityKwh"), 35.04),
            charge_power_w        = inv_max_w,
            discharge_power_w     = inv_max_w,
            export_limit_w        = int(_max_export_kw(self) * 1000),
            import_limit_w        = import_limit_w,
            import_limit_verified = _as_bool(prefs.get("fluxSiteImportVerified", False)),
            efficiency            = _as_float(prefs.get("batteryEfficiency"), 94.0) / 100.0,
            wear_p_per_kwh        = self._wear_p_per_kwh(),
            reserve_pct           = _flux_reserve_pct(self),
            policy_floor_pct      = self._flux_planner_floor_pct(),
            # max_charge_soc_pct is left at FluxSite's own 100. It used to be
            # read from a "fluxMaxChargeSocPct" setting that no dialog field
            # ever wrote, so only a hand-edited settings file could move it.
        )

    def _flux_inputs(self, observed, observed_at):
        """Everything plan() is allowed to see."""
        tz    = _london_tz()
        prefs = self.pluginPrefs
        now   = datetime.now(timezone.utc)
        verified, _why = self._flux_tariff_verified()

        bands = None
        bands_why = ""
        try:
            imp_spans = self._flux_planning_spans("flux_import_slots")
            exp_spans = self._flux_planning_spans("flux_export_slots")
            # 5.129.1: planning reads a side Octopus has not published yet as the
            # last published day's prices; see _flux_planning_spans.
            bands = _flux_strategy.derive_bands(imp_spans, exp_spans, tz, now)
            if bands is None:
                # 5.130.0: say which side is missing and from when. 5.153.2: an
                # empty store after a restart is not Octopus publishing nothing.
                bands_why = (_flux_strategy.bands_problem(imp_spans, exp_spans, tz, now)
                             if self.store.get("flux_rates_at") else
                             "no Flux prices have been read since the plugin started")
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Flux] band derivation failed: {exc!r}")

        house = None
        try:
            house = _flux_strategy.HalfHourProfile(
                self.store.get("consumption_profile", []), tz,
                day_slots=self._day_profiles() or None,
                routine=self._weekly_routine())
        except (ValueError, TypeError) as exc:
            self.logger.debug(f"[Flux] no usable consumption profile: {exc}")

        pv   = self._flux_pv_forecast()
        site = self._flux_site()

        # AGES COME FROM SUCCESSFUL FETCHES, not from when a task last ran.
        # `last_forecast` is stamped whether the fetch worked or not, so a
        # forecast that has been failing for six hours would read as fresh.
        rates_at    = float(self.store.get("flux_rates_at") or 0.0)
        forecast_at = float(self.store.get("forecast_ok_at") or 0.0)
        profile_at  = float(self.store.get("profile_built_at") or 0.0)
        age = (lambda stamp: (time.time() - stamp) if stamp else None)

        flows = _flux_strategy.FluxFlows(
            pv_w      = observed["pvPowerWatts"],
            house_w   = observed["homePowerWatts"],
            grid_w    = observed["gridPowerWatts"],
        )
        return _flux_strategy.FluxInputs(
            now             = now,
            local_tz        = tz,
            bands           = bands,
            site            = site,
            soc_pct         = observed["batterySoc"],
            house           = house,
            pv              = pv,
            flows           = flows,
            commitments     = self._flux_commitments(),
            storm_fill      = self._storm_active(),
            tariff_verified = verified,
            commissioned    = _as_bool(prefs.get("fluxCommissioned", False)),
            enabled         = _as_bool(prefs.get("fluxEnabled", False)),
            rates_age_s     = age(rates_at),
            forecast_age_s  = age(forecast_at),
            profile_age_s   = age(profile_at),
            telemetry_age_s = max(0.0, time.time() - observed_at),
            flows_age_s     = max(0.0, time.time() - observed_at),
            day_rate_import_today = self._day_rate_import_today(),
            sale_priority   = self._flux_sale_priority(),
            bands_problem   = bands_why,
            # 5.150.6: when the peak sale last stopped for being too small. The
            # planner works out whether it falls in the current peak itself.
            sale_paused_at  = self.store.get("flux_sale_paused_at"),
        )

    def _flux_sale_priority(self):
        """The joined Saving Sessions, as (start, end), for the peak sale (5.127.0).

        CliveS, 28-Sep-2026: "yes line the peak sale up with the session". The
        planner sells a session's share of the spare during the session rather
        than before it. It only decides WHEN in the 4pm-7pm sale energy goes; a
        session still has no energy of its own on Flux (5.126.0).
        """
        out = []
        for window in (self.store.get("saving_sessions_windows") or []):
            if window.get("direction") != SAVING_SESSION_TURN_DOWN:
                continue
            try:
                start = datetime.fromisoformat(str(window["start"]))
                end   = datetime.fromisoformat(str(window["end"]))
            except (KeyError, TypeError, ValueError):
                continue
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            if end > start:
                out.append((start, end))
        return tuple(sorted(out))

    def _flux_target(self, decision, observed_at):
        """A leased FluxTarget, or None.

        TWO LEASES. The DECISION lease (decision_at .. decision_until) says how
        long this PLAN may speak for the plant; `decision_at` is when the plan was
        made, taken from the decision itself, so a renewal cannot become a
        re-stamp of an expired plan. The OBSERVATION lease (observed_at ..
        expires_at) says how long the reading behind it can be trusted, and that
        is seconds.
        """
        if decision is None or not decision.owns or decision.decision_until is None:
            return None
        now      = datetime.now(timezone.utc)
        made_at  = decision.decision_at or now
        observed = datetime.fromtimestamp(observed_at, tz=timezone.utc)
        until    = decision.decision_until
        if until <= now or made_at > now:
            return None
        if (until - made_at) > timedelta(minutes=30) or (now - made_at) > timedelta(minutes=30):
            return None                 # an expired plan is re-planned, never re-stamped
        expires = min(observed + timedelta(seconds=FLUX_OBSERVATION_LEASE_S), until)
        if expires <= now or observed > now:
            return None
        try:
            return _FluxTarget(
                decision_at          = made_at,
                decision_until       = until,
                observed_at          = observed,
                expires_at           = expires,
                ems_mode             = int(decision.ems_mode),
                charge_limit_w       = int(decision.charge_limit_w),
                discharge_limit_w    = int(decision.discharge_limit_w),
                charge_cutoff_pct    = round(float(decision.charge_cutoff_pct), 1),
                discharge_cutoff_pct = round(float(decision.discharge_cutoff_pct), 1),
            )
        except (TypeError, ValueError) as exc:
            log(f"[Flux] Could not build a target from the decision ({exc}) - "
                f"standing down this cycle", level="WARNING")
            return None

    # ---- release and pre-emption ------------------------------------------

    def _flux_release(self, reason, preempted=False, quiet=False, keep_fault_run=False):
        """Hand the inverter back to the baseline and stop owning it.

        `preempted` starts the stand-down period AND changes what an unconfirmed
        hand-back means. At a window end, nobody else wants the registers, so the
        claim is kept and retried. Under pre-emption, retrying a baseline restore
        would put mode 2 over the top of whatever the new owner has just written,
        so the claim is given up outright — which is honest, because somebody
        else really has taken over.

        `keep_fault_run` (batch H, point 11). Letting go ends the run of faults
        that _flux_claim_waits_only_on_a_fault counts from: a window that has
        ended, a pre-emption, a sleep or a stop leaves nothing for that count to
        protect, and a stamp left behind was held against the next fault,
        however much later. The hand-backs the supervisor makes because of a
        trouble of its OWN (a fault, a missed reading, a decision it could not
        lease) pass True: forgetting there would start the count again at every
        fault, and a supervisor that keeps failing would keep the cheap window
        from the manager's fallback for ever.
        """
        if not keep_fault_run:
            self.store["flux_fault_since"] = 0.0
        ex = getattr(self, "flux_executor", None)
        if ex is None:
            return ""
        result = ""
        try:
            if ex.owns_control:
                self._flux_refresh_baseline(ex)
                result = ex.step(None, datetime.now(timezone.utc),
                                 communications_ok=bool(self.modbus and self.modbus.connected))
                if result == "released":
                    # `quiet` covers only the confirmed hand-back at start-up;
                    # an unconfirmed one always warns, below.
                    if not quiet:
                        log(f"[Flux] Control handed back - {reason}. The inverter is on the "
                            f"baseline the manager expects, with the discharge floor at "
                            f"{self._policy_discharge_floor_pct():.0f}%.")
                elif preempted:
                    yielded = ex.step(None, datetime.now(timezone.utc),
                                      supervisor_owns=True,
                                      communications_ok=bool(self.modbus and self.modbus.connected))
                    log(f"[Flux] Hand-back to the baseline was not confirmed "
                        f"({result}; {ex.last_error or 'no detail'}), so the claim has "
                        f"been given up outright - {reason} owns the inverter now and "
                        f"the manager's verify pass will settle the limits.",
                        level="WARNING")
                    result = yielded
                else:
                    log(f"[Flux] Hand-back is not yet confirmed ({result}; "
                        f"{ex.last_error or 'no detail'}) - the supervisor keeps the "
                        f"claim and retries.", level="WARNING")
        except self.StopThread:
            raise    # plugin shutdown (self.sleep in a Modbus read): not a fault
        except Exception as exc:                        # noqa: BLE001
            log(f"[Flux] Hand-back raised {exc!r} - keeping the claim and retrying",
                level="ERROR")
            result = "pending"
        self.store["flux_applied_key"] = None
        self.store["flux_last_result"] = result
        if preempted:
            self.store["flux_preempted_at"] = time.time()
            self.store["flux_clear_ticks"]  = 0
        return result

    def _flux_preempt(self, reason):
        """Called by anything about to write to the inverter itself, BEFORE it writes.

        Returns True when Flux no longer holds the claim. A False return is worth
        logging by the caller but must never block it: the other owner outranks
        Flux by definition, and a paid window does not wait.

        Cheap and safe when Flux is off.
        """
        self.store["flux_manual_preempt"]    = reason
        # Its OWN stamp (v5.114.0). The expiry used to read flux_preempted_at, which
        # the supervisor re-stamps on every tick an owner stands — and this flag IS
        # an owner — so the five minutes restarted every tick and never ran out.
        # Live 21-Sep 18:01 and 26-Sep 02:01: Flux stood aside until the next
        # plugin restart, missing a cheap-window charge and a peak.
        self.store["flux_manual_preempt_at"] = time.time()
        # Somebody else has the inverter now, so a run of faults of Flux's own
        # is over whether or not Flux still held the claim (batch H, point 11).
        self.store["flux_fault_since"] = 0.0
        ex = getattr(self, "flux_executor", None)
        if ex is None or not ex.owns_control:
            self.store["flux_preempted_at"] = time.time()
            self.store["flux_clear_ticks"]  = 0
            return True
        self._flux_release(f"pre-empted by {reason}", preempted=True)
        if self._flux_owns_control():
            log(f"[Flux] {reason} is taking the inverter, but the Flux claim could "
                f"not be relinquished ({ex.last_error or 'no detail'}). Proceeding - "
                f"the new owner's own writes stand.", level="WARNING")
            return False
        return True

    def _flux_clear_preempt(self):
        if self.store.get("flux_manual_preempt"):
            self.store["flux_manual_preempt"] = ""

    def _flux_window_ended(self):
        """A paid window has finished on its own clock and the inverter is back.

        Like solar overflow at 4pm, this is scheduled, not a pre-emption, so it owes
        no stand-down. 2-Nov-2026: the driver re-stamped both timers until 18:02:39,
        the flag took five minutes to lapse and the stand-down five more, so the sale
        was off for about ten minutes of the peak. The clear ticks still apply.
        """
        self._flux_clear_preempt()
        self.store["flux_preempted_at"] = 0.0

    def _flux_fault_backoff_left(self):
        """Seconds left of the wait after a fault of the supervisor's own, or 0.

        Audit of batch B, 06-12-2026. A fault is not a pre-emption and owes no
        five-minute stand-down, but with no wait at all a fault after the claim
        made Flux claim and hand back on every tick. Only claiming waits: every
        hand-back path runs whatever this says. A stamp from the future (the
        clock was set back) counts as lapsed, so it can never block for ever.
        """
        try:
            at = float(self.store.get("flux_fault_at") or 0.0)
        except (TypeError, ValueError):
            return 0.0
        if at <= 0.0:
            return 0.0
        since = time.time() - at
        if since < 0.0 or since >= FLUX_FAULT_BACKOFF_S:
            return 0.0
        return FLUX_FAULT_BACKOFF_S - since

    def _flux_stand_down_over(self):
        """True when the stand-down has expired and the coast has been clear for
        several consecutive ticks. One clear reading is not evidence."""
        since = time.time() - float(self.store.get("flux_preempted_at") or 0.0)
        if since < FLUX_PREEMPT_COOLDOWN_S:
            return False
        return int(self.store.get("flux_clear_ticks") or 0) >= FLUX_RECLAIM_TICKS

    def _flux_may_claim(self):
        """True when nothing holds Flux back from claiming: no wait after a fault
        of its own, the stand-down over and the coast clear."""
        if self._flux_fault_backoff_left() > 0.0:
            return False
        return self._flux_stand_down_over()

    def _flux_claim_waits_only_on_a_fault(self):
        """True while the wait after a fault is the only thing between Flux and its claim.

        Read by _flux_owns_cheap_window alone. Bounded by FLUX_FAULT_GIVE_UP_S,
        counted from the first fault of a run (flux_fault_since, cleared by a
        clean step once a whole wait has passed with no new fault, and whenever
        Flux lets go for a reason that is not a trouble of its own or is
        switched off: see _flux_release), so a
        supervisor that keeps failing does not keep the window from the
        manager's fallback. A damaged stamp, or one from the future, keeps
        nothing.
        """
        if self._flux_fault_backoff_left() <= 0.0 or not self._flux_stand_down_over():
            return False
        try:
            since = float(self.store.get("flux_fault_since") or 0.0)
        except (TypeError, ValueError):
            return False
        if since <= 0.0:
            return False
        return 0.0 <= time.time() - since < FLUX_FAULT_GIVE_UP_S

    # ---- the tick ----------------------------------------------------------

    def _flux_supervisor_tick(self):
        """The whole Flux control path, once per plugin tick. Self-locking."""
        if not self._flux_enabled():
            with self._state_lock:
                # Switched off, Flux takes no steps, so nothing else would ever
                # forget a fault it was in the middle of (batch H, point 11).
                # Both stamps go: the wait before claiming again belongs to a
                # supervisor that is running.
                self.store["flux_fault_since"] = 0.0
                self.store["flux_fault_at"]    = 0.0
                # Guarded like the enabled branch (review 06-12-2026): building
                # the executor, the owner check and the owner-branch step could
                # raise out of here and into the tick.
                # The traceback is limited as a tick stage's is (audit of batch
                # B): the first at once, then one in ten minutes with a count,
                # and one line when it mends. It was one traceback every tick.
                faults = _tick_stages.for_plugin(self)
                try:
                    self._flux_recover_while_disabled()
                except self.StopThread:
                    raise
                except Exception:
                    unreported = faults.note_failure("Flux recovery while off", time.time())
                    if unreported is not None:
                        self.logger.exception(
                            "[Flux] Recovery while switched off raised, so it is tried "
                            "again on the next tick." + faults.more_words(unreported))
                else:
                    faults.recovered("Flux recovery while off", tag="[Flux]",
                                     what="Recovery while switched off")
            return
        with self._state_lock:
            # ITS OWN NAME FOR ITS OWN COUNT (audit of batch D). The tick wraps
            # this method in a stage called "Flux supervisor". Counting the
            # step's faults under that same name made the stage, which exits
            # cleanly because the fault is caught here, announce "working
            # again" on every tick while the step still failed.
            faults = _tick_stages.for_plugin(self)
            try:
                self._flux_supervisor_step()
            except self.StopThread:
                # Plugin shutdown, raised by self.sleep() inside a Modbus read: a
                # normal stop, not a fault, so no release path and no traceback.
                raise
            except Exception:
                # A SHORT WAIT BEFORE THE NEXT CLAIM (audit of batch B). Read by
                # _flux_may_claim only, so the hand-back below and every later
                # one are never delayed by it.
                self.store["flux_fault_at"] = time.time()
                # The first fault of a run, for _flux_claim_waits_only_on_a_fault.
                if not self.store.get("flux_fault_since"):
                    self.store["flux_fault_since"] = time.time()
                unreported = faults.note_failure(FLUX_STEP_FAULT_NAME, time.time())
                if unreported is not None:
                    self.logger.exception(
                        "[Flux] Supervisor raised, so control is handed back and it "
                        "carries on." + faults.more_words(unreported))
                # NOT A PRE-EMPTION (review 06-12-2026). This passed
                # preempted=True, which told the release that somebody else had
                # taken the inverter: a five-minute stand-down after any fault of
                # our own, and, when the hand-back was not confirmed, the claim
                # given up with nobody holding it. A fault of our own hands back
                # as a window end does: no stand-down, and an unconfirmed
                # hand-back keeps the claim and is retried on the next tick.
                try:
                    self._flux_release("the supervisor hit an error", keep_fault_run=True)
                except self.StopThread:
                    raise
                except Exception:
                    pass
            else:
                faults.recovered(FLUX_STEP_FAULT_NAME, tag="[Flux]", what="The supervisor")
                # A whole wait with no new fault ends the run of faults.
                if self.store.get("flux_fault_since") and self._flux_fault_backoff_left() <= 0.0:
                    self.store["flux_fault_since"] = 0.0

    def _flux_recover_while_disabled(self):
        """Reconcile a claim left behind, without arming any trading.

        Two ways to get here with a claim outstanding: the feature switched off
        mid-window, or a restart finding a journal from a previous run. Neither
        may simply drop the executor — the claim is durable, the hardware may
        still be in a Flux mode, and discarding the object loses the only thing
        that knows to reconcile. So the executor is ADOPTED (built if a journal
        exists), released, and only let go once the release is confirmed.

        No target is ever offered on this path, so nothing here can trade.
        """
        # A manual pre-emption lapses here too (review 06-12-2026). The clear
        # lived only in _flux_supervisor_step, which does not run while Flux is
        # off, and _flux_preempt sets the flag whether Flux is on or not: so the
        # status read "switched off; X owns the inverter" and the journal was
        # kept until the next restart. A state that is still true (an import in
        # flight, a paused manager) has its own entry in _flux_other_owner.
        if (self.store.get("flux_manual_preempt")
                and time.time() - float(self.store.get("flux_manual_preempt_at") or 0.0)
                >= FLUX_PREEMPT_COOLDOWN_S):
            self._flux_clear_preempt()
        ex = getattr(self, "flux_executor", None)
        if ex is None:
            if not FLUX_AVAILABLE or self.modbus is None:
                return
            try:
                if not os.path.exists(self._flux_journal_path()):
                    self.store["flux_status"] = "off"
                    return
            except Exception:
                return
            ex = self._flux_ensure_executor(allow_create=True)
            if ex is None:
                return
            log("[Flux] A claim journal was found while the strategy is switched "
                "off - reconciling the inverter back to the baseline before "
                "standing down.", level="WARNING")
        owner = self._flux_other_owner()
        if owner:
            # Keep the executor AND journal throughout the external owner's
            # tenure, including later ticks when owns_control is already false.
            try:
                result = ex.step(
                    None, datetime.now(timezone.utc), supervisor_owns=True,
                    communications_ok=bool(self.modbus and self.modbus.connected))
            except self.StopThread:
                raise    # plugin shutdown: not a fault
            except Exception as exc:
                self.logger.warning(f"[Flux] Disabled stand-aside still pending: {exc}")
                result = "pending"
            self.store["flux_last_result"] = result
            self.store["flux_status"] = f"switched off; {owner} owns the inverter"
            return
        # Always step after the owner leaves: its exclusive ownership does not
        # prove the baseline. The real executor reconciles supervisor handback
        # even though owns_control was false while that owner was active.
        try:
            ex.configure_baseline(**self._flux_baseline())
            result = ex.step(None, datetime.now(timezone.utc),
                             communications_ok=bool(self.modbus and self.modbus.connected))
        except self.StopThread:
            raise    # plugin shutdown (self.sleep in a Modbus read): not a fault
        except Exception as exc:
            self.logger.warning(f"[Flux] Disabled recovery still pending: {exc}")
            result = "pending"
        self.store["flux_last_result"] = result
        if result != "released":
            self.store["flux_status"] = "switched off, but the hand-back is not confirmed - retrying"
            return
        self.flux_executor = None
        self.store["flux_status"] = "off"
        try:
            os.remove(self._flux_journal_path())
        except OSError:
            pass

    def _flux_supervisor_step(self):
        """One pass. Caller holds _state_lock."""
        ex = self._flux_ensure_executor()
        if ex is None:
            self.store["flux_status"] = "unavailable"
            return

        comms = bool(self.modbus and self.modbus.connected)

        # A manual pre-emption is sticky for the stand-down and then lets go. The
        # STATE it leaves behind (an import in flight, a paused manager) keeps its
        # own entry below for as long as it is really true.
        if (self.store.get("flux_manual_preempt")
                and time.time() - float(self.store.get("flux_manual_preempt_at") or 0.0)
                >= FLUX_PREEMPT_COOLDOWN_S):
            self._flux_clear_preempt()

        owner = self._flux_other_owner()
        if owner != (self.store.get("flux_owner_reason") or ""):
            # Say so when Flux starts or stops standing aside. Silence here is how
            # a whole peak window went by on 17-Sep-2026 with nobody knowing why.
            if owner:
                log(f"[Flux] Standing aside: {owner}.")
            elif self.store.get("flux_owner_reason"):
                log(f"[Flux] No longer standing aside ({self.store.get('flux_owner_reason')} has ended).")
        self.store["flux_owner_reason"] = owner
        if owner:
            # NEVER a baseline restore here. By the time an owner is VISIBLE to
            # this pass it has already written its own mode and limits — every
            # path that takes the inverter calls _flux_preempt first, which is
            # where the clean, ordered hand-back happens. Restoring now would put
            # mode 2 over the top of a live paid export, which is the exact
            # failure the ordered pre-emption exists to prevent. So the claim is
            # given up with no writes at all, and the new owner plus the
            # manager's verify pass settle the registers.
            if self._flux_owner_owes_no_stand_down(owner):
                # A stand-aside that ends on the clock is not a pre-emption: no
                # stand-down, and its ticks count as clear, so the peak is
                # claimed on the first tick after 16:00 rather than at 16:05, and
                # the cheap window on the first tick after 02:00 (5.146.1).
                self.store["flux_clear_ticks"] = int(
                    self.store.get("flux_clear_ticks") or 0) + 1
            else:
                self.store["flux_clear_ticks"]  = 0
                self.store["flux_preempted_at"] = time.time()
            self.store["flux_last_result"]  = ex.step(
                None, datetime.now(timezone.utc),
                supervisor_owns=True, communications_ok=comms)
            self.store["flux_applied_key"]  = None
            self.store["flux_status"] = f"standing down - {owner}"
            return
        self.store["flux_clear_ticks"] = int(self.store.get("flux_clear_ticks") or 0) + 1

        if not comms:
            # The executor keeps the claim and reports pending: a lost connection
            # is not an acknowledgement that anything stopped, and nothing here
            # is a hardware timer.
            self.store["flux_last_result"] = ex.step(
                None, datetime.now(timezone.utc), communications_ok=False)
            self.store["flux_status"] = "inverter unreachable - claim held, not confirmed"
            return

        observation = self._flux_observation()
        if observation is None:
            if ex.owns_control and self._flux_hold_through_missed_reading():
                # Nothing is sent, not even a renewal: the executor is given a
                # target only with a fresh reading behind it.
                self.store["flux_status"] = (
                    "an inverter reading was missed, so the running plan is held")
                return
            if ex.owns_control:
                self._flux_release("the inverter readings could not be refreshed",
                                   keep_fault_run=True)
            self.store["flux_observation_misses"] = 0
            self.store["flux_status"] = "no usable inverter reading"
            return
        self.store["flux_observation_misses"] = 0
        observed, observed_at = observation

        inputs   = self._flux_inputs(observed, observed_at)
        decision = _flux_strategy.plan(inputs)
        self.store["flux_decision"] = decision
        # 5.150.6: remember a sale that stopped for being too small, so it restarts in
        # the same peak only at MIN_RESTART_KWH (the 04-12-2026 flip-flop).
        if getattr(decision, "sale_tail", False):
            self._flux_set_sale_pause(decision.decision_at)
        self.store["flux_status"]   = _flux_strategy.describe(decision)
        self._flux_log_decision(decision)

        # A late announcement must re-plan at once rather than ride out the
        # applied command: the reservation it creates changes what is spare.
        signature = _flux_strategy.commitment_signature(inputs.commitments)
        if signature != self.store.get("flux_commitment_signature"):
            if self.store.get("flux_commitment_signature") is not None:
                log(f"[Flux] Grid-event commitments changed - re-planning. "
                    f"{len(inputs.commitments)} now stand.")
            self.store["flux_commitment_signature"] = signature
            self.store["flux_applied_key"] = None

        if not decision.owns:
            if ex.owns_control:
                self._flux_release(
                    decision.reason,
                    quiet=self._flux_waiting_for_first_prices(decision))
            return

        if not ex.owns_control and not self._flux_may_claim():
            self.store["flux_status"] = (
                "waiting a minute after an error of its own before taking control again"
                if self._flux_fault_backoff_left() > 0.0 else
                "waiting out the stand-down period after being pre-empted")
            return

        # RENEWED EVERY TICK FROM A FRESH OBSERVATION. A skip longer than the
        # observation lease would leave the executor holding a decision whose
        # reading had expired, and nothing on the inverter enforces that lease.
        # The executor's renewal path is read-back only when the command has not
        # changed, which is what makes this affordable.
        target = self._flux_target(decision, observed_at)
        if target is None:
            if ex.owns_control:
                self._flux_release("the decision could not be leased", keep_fault_run=True)
            return

        result = ex.step(target, datetime.now(timezone.utc), communications_ok=True)
        self.store["flux_last_step"]   = time.time()
        self.store["flux_last_result"] = result
        if result == "applied":
            self.store["flux_applied_key"]   = decision.control_key()
            self.store["flux_pending_since"] = 0.0
            self.store["flux_refused"]       = False
            # Review 06-12-2026: a sale that is running again is no longer a
            # stopped sale. Left set, the stamp kept the restart bar on a sale
            # that had already restarted, so it stopped under MIN_RESTART_KWH,
            # not MIN_TRADE_KWH, and flipped around 1.0 kWh as it had around 0.5.
            # Cleared only once the inverter has the sale: a plan still waiting
            # out a stand-down, or not acknowledged, has restarted nothing.
            if decision.mode == _flux_strategy.MODE_EXPORT:
                self._flux_set_sale_pause(None)
        else:
            self.store["flux_applied_key"] = None
            if result == "pending":
                self._flux_note_pending(ex, decision)
            else:
                self.store["flux_pending_since"] = 0.0
                self._flux_note_refused(ex, decision, result)

    # ------------------------------------------------------------------
    # The stopped-sale stamp, kept across a restart (5.153.1)
    # ------------------------------------------------------------------
    # 21-12-2026: the plugin was restarted at 18:34, inside the peak, with the
    # sale stopped since 17:26 and 0.5 to 0.8 kWh spare. The stamp lived in
    # memory only, so the new process took 0.5 kWh for the first sale of the
    # peak and sold for 36 seconds before stopping again. It is not a claim on
    # the inverter (that stays with flux_execution's journal): it is a fact
    # about this peak, and the planner itself ignores one from another peak or
    # from the future, so an old one in the file can do nothing.

    @staticmethod
    def _flux_sale_pause_day(stamp):
        """The London day a stopped-sale stamp belongs to, or None for no stamp.

        Asked of the value itself, not with isinstance: the tests put their own
        clock class in place of `datetime`, and a real time is not one of those.
        """
        try:
            if stamp is None or stamp.tzinfo is None:
                return None
            tz = _london_tz()
            return stamp.astimezone(tz if tz is not None else timezone.utc).date()
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None

    def _flux_set_sale_pause(self, stamp):
        """Keep when the peak sale stopped as too small; None once it runs again.

        Saved at once when a stop begins, ends, or moves to another day. While a
        sale stays stopped the stamp moves on every pass, and those moves ride
        the ordinary five-minute save: any time in the same peak says the same
        thing to the planner.
        """
        before = self.store.get("flux_sale_paused_at")
        self.store["flux_sale_paused_at"] = stamp
        if self._flux_sale_pause_day(before) != self._flux_sale_pause_day(stamp):
            # The stamp is in the store first, so the file gets the new one. A
            # save that fails must not fault this pass, which is about to act on
            # the inverter: the five-minute save tries again.
            try:
                self._save_accumulators()
            except Exception as exc:                    # noqa: BLE001
                self.logger.warning(
                    f"[Flux] The stopped-sale time could not be saved at once ({exc!r}). "
                    f"The next five-minute save carries it. A restart before then "
                    f"would let the peak sale start again at the smaller size.")

    def _flux_sale_pause_text(self):
        """The stamp as text for accumulators.json, or None."""
        stamp = self.store.get("flux_sale_paused_at")
        if self._flux_sale_pause_day(stamp) is None:
            return None
        return stamp.astimezone(timezone.utc).isoformat()

    def _flux_restore_sale_pause(self, text):
        """Put back a stamp read from accumulators.json. Anything that is not a
        time with its zone is left out: the planner then sees no stopped sale,
        which is what it saw before this was kept."""
        try:
            stamp = datetime.fromisoformat(text) if isinstance(text, str) else None
        except ValueError:
            stamp = None
        if self._flux_sale_pause_day(stamp) is None:
            return
        self.store["flux_sale_paused_at"] = stamp

    def _flux_hold_through_missed_reading(self):
        """Count a missed inverter reading; True while the running plan rides it out.

        Review 06-12-2026: one failed direct read (three registers, any one of
        them) handed a running sale or charge back to the baseline, and the next
        tick claimed it again: ten seconds of a paid export lost and two sets of
        register writes, for each dropped read. Now the plan already on the
        inverter is left alone through FLUX_OBSERVATION_MISS_LIMIT - 1 misses in
        a row and handed back on the next.

        Held only while it is safe to say nothing: a plan the inverter has
        confirmed, whose own lease has not run out (a lease ends at the next band
        edge or window end, and that must not wait on a reading). Nothing is
        written during a hold. The inverter's own floors still stop a discharge.
        """
        misses = int(self.store.get("flux_observation_misses") or 0) + 1
        self.store["flux_observation_misses"] = misses
        decision = self.store.get("flux_decision")
        until    = getattr(decision, "decision_until", None)
        if (misses >= FLUX_OBSERVATION_MISS_LIMIT
                or self.store.get("flux_applied_key") is None
                or not getattr(decision, "owns", False)
                or until is None
                or until <= datetime.now(timezone.utc)):
            return False
        if misses == 1:
            log("[Flux] An inverter reading could not be refreshed. The plan running "
                "on the inverter is left as it is for up to two more tries before "
                "control is handed back.")
        return True

    def _flux_note_refused(self, ex, decision, result):
        """A plan the executor would not run must not keep the manager waiting.

        Review 02-10-2026: the executor refused a cheap-window charge it judged
        invalid, released, and said so only in `last_error`. Nothing here read
        it, so `_flux_owns_cheap_window` went on telling the manager that Flux
        had the window, and neither of them charged. Now a refusal is logged
        once per episode and hands the window back until Flux applies again.
        """
        err = str(getattr(ex, "last_error", "") or "")
        if result != "released" or not err or not getattr(decision, "owns", False):
            return
        if not self.store.get("flux_refused"):
            log(f"[Flux] The inverter controller refused the plan ({err}), so Flux is "
                f"not running it. The manager's own plan covers this window until "
                f"Flux can apply one.", level="WARNING")
        self.store["flux_refused"] = True

    def _flux_note_pending(self, ex, decision):
        """Record an unacknowledged command and keep retrying it.

        There is deliberately NO timeout that declares somebody else has taken
        over: `supervisor_owns` means another owner really has the registers, and
        saying so because a clock ran out would be a lie told to the one component
        that must not be lied to. So the claim stands and the release is retried
        every tick, with one ERROR at the start and one an hour after that, until
        it is confirmed or a real owner pre-empts it.
        """
        started = float(self.store.get("flux_pending_since") or 0.0)
        now     = time.time()
        if not started:
            self.store["flux_pending_since"] = now
            self.store["flux_pending_logged"] = now
            # THE WINDOW ENDING IS NOT A FAULT. A renewal issued in the last seconds
            # of the window is refused by the executor, because its lease may not
            # outlive the window — which is correct, and it is what happens at 19:00
            # and 05:00 every day. Logging that as a WARNING about an inverter that
            # "did not acknowledge" reads as a failure (live, 17-Sep-2026 19:00:33)
            # and would teach the reader to ignore the message that matters.
            until = getattr(decision, "decision_until", None)
            if until is not None and until <= datetime.now(timezone.utc):
                log(f"[Flux] The {decision.mode} window ended while the last command "
                    f"was still in flight, so it was not renewed. The inverter goes "
                    f"back to the manager on the next tick.")
                return
            log(f"[Flux] The inverter did not acknowledge the {decision.mode} "
                f"command ({ex.last_error or 'no detail'}). The supervisor keeps the "
                f"claim and retries; the ordinary manager stays hands-off while a "
                f"claim is outstanding.", level="WARNING")
            return
        if now - float(self.store.get("flux_pending_logged") or 0.0) < 3600:
            return
        self.store["flux_pending_logged"] = now
        log(f"[Flux] The inverter has not acknowledged a Flux command for "
            f"{int((now - started) // 60)} minutes ({ex.last_error or 'no detail'}). "
            f"The claim is still outstanding and the ordinary manager is hands-off. "
            f"Switch the Flux strategy off in the plugin configuration to force a "
            f"reconciled hand-back.", level="ERROR")

    def _flux_waiting_for_first_prices(self, decision):
        """True for a deferral made before this run's first Flux price read.

        After a restart the supervisor steps about 30 seconds before the first
        Octopus read, so it logged "no Flux decision - Octopus has published no
        Flux import prices at all" and a hand-back saying the same, at every
        start (CliveS, 25-Nov-2026). Bounded in time, and ended by a read that
        fails, so a real absence of prices still speaks.
        """
        if decision is None or decision.mode != _flux_strategy.MODE_DEFER:
            return False
        if self.store.get("flux_rates_at") or self.store.get("flux_rates_problem"):
            return False
        first = self.store.get("flux_first_step_at")
        if not first:
            self.store["flux_first_step_at"] = first = time.time()
        return time.time() - first < FLUX_STARTUP_QUIET_S

    def _flux_log_decision(self, decision):
        """One line when the plan changes, and not the same few lines over and over.

        flux_strategy.note_to_log() decides, by what the inverter is asked to do and by
        the text with its figures masked. The figures move every tick, and one sitting on
        a threshold puts a whole sentence in and out. See note_key() and note_to_log().
        """
        # Not stored as logged, so it speaks if it outlasts the start-up wait.
        if self._flux_waiting_for_first_prices(decision):
            return
        # The resting state is not news: it was logged after every window and
        # every start, and CliveS asked for it to go (25-Nov-2026). It forgets
        # what was logged before it, so the next real plan always logs.
        if decision.reason == _flux_strategy.OUTSIDE_WINDOWS_REASON:
            self.store["flux_notes_said"] = None
            return
        speak, self.store["flux_notes_said"] = _flux_strategy.note_to_log(
            decision, self.store.get("flux_notes_said"), time.time())
        if speak:
            log(f"[Flux] {_flux_strategy.describe(decision)}")

    # ------------------------------------------------------------------
    # 5.152.0 - the plan ahead (forward_plan.py)
    #
    # What the battery is expected to do in each half hour from now, and why,
    # published for people and for other things to read: /api/plan on the
    # plugin's own dashboard, forward_plan.json in the plugin's data folder,
    # four Battery Manager states and the "Show the Plan Ahead" menu item.
    # Every half hour is decided by flux_strategy.plan(), given the inputs the
    # supervisor is given. Nothing here commands the inverter or reads it.
    # ------------------------------------------------------------------

    def _forward_plan_inputs(self):
        """The FluxInputs the supervisor would plan on now, or None.

        Built from the reading the poll already holds. No Modbus read is made
        for a plan: the supervisor's own direct read is for a decision it is
        about to act on, and a plan is not one.
        """
        data    = self.latest_inverter_data or {}
        keys    = ("batterySoc", "pvPowerWatts", "homePowerWatts", "gridPowerWatts")
        try:
            read_at  = float(data.get("_read_at") or 0.0)
            observed = {k: float(data[k]) for k in keys}
        except (KeyError, TypeError, ValueError):
            return None
        if not read_at:
            return None
        return self._flux_inputs(observed, read_at)

    def _forward_plan_later_pv(self):
        """The solar forecast for the plan's later slots: the supervisor's own,
        with the days after tomorrow added. None when it cannot be built, and
        the plan then uses the supervisor's and stops where that runs out."""
        try:
            return self._flux_pv_forecast(include_ahead=True)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Plan] no forecast beyond tomorrow: {exc!r}")
            return None

    def _forward_plan_unavailable(self):
        """Why no plan can be made at all, or "". Checked before any inputs are
        built, so a strategy that is switched off does no planning work."""
        if _forward_plan is None:
            return "the plan module could not be loaded"
        if not FLUX_AVAILABLE:
            return "the Flux planner could not be loaded"
        if _london_tz() is None:
            return "the time zone could not be worked out"
        if not _as_bool(self.pluginPrefs.get("fluxEnabled", False)):
            return "the Flux strategy is switched off"
        if not self._flux_enabled():
            return "the Flux strategy has not been commissioned"
        return ""

    def _forward_plan_wait(self):
        """Seconds until the plan ahead is worked out again (5.153.1).

        The full interval while a fresh plan is on show. FORWARD_PLAN_RETRY
        while there is none, or an older one is being held over: 21-12-2026,
        the first pass after a restart ran eleven seconds before the prices
        were read, and "No plan" then stood for the whole five minutes.
        """
        held = getattr(self, "_forward_plan_payload", None)
        if (isinstance(held, dict) and held.get("available")
                and not held.get("heldBecause")):
            return FORWARD_PLAN_INTERVAL
        return FORWARD_PLAN_RETRY

    def _forward_plan_restore(self):
        """Put the last run's plan back on show after a restart (5.153.2).

        No plan can be made until the prices are read, well over a minute into a
        start, and the first pass wrote "No plan" over a good one only a few
        minutes old (21-12-2026, 19:45:03). It is held as any older plan is:
        marked, tried again every FORWARD_PLAN_RETRY seconds, and given up
        FORWARD_PLAN_KEEP_S after it was MADE, not after the restart. The Battery
        Manager states are not written here: they still carry it.
        """
        if self._forward_plan_unavailable():
            return
        try:
            with open(os.path.join(self.data_dir, FORWARD_PLAN_FILE),
                      encoding="utf-8") as fh:
                held = json.load(fh)
            if (held["version"] != 1 or held["available"] is not True
                    or not isinstance(held["slots"], list) or not held["slots"]
                    or not isinstance(held["summary"], dict)):
                return
            made = datetime.fromisoformat(held["madeAt"].replace("Z", "+00:00"))
            age  = (datetime.now(timezone.utc) - made).total_seconds()
            words = self._forward_plan_own_words(held)
        except FileNotFoundError:
            return
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Plan] the last plan could not be read back: {exc!r}")
            return
        if words is None or not 0 <= age <= FORWARD_PLAN_KEEP_S:
            return
        held["heldBecause"] = "the plugin has just restarted"
        with _FORWARD_PLAN_PUBLISH_LOCK:
            self._forward_plan_payload = held
            self._forward_plan_at      = made.timestamp()
            self._forward_plan_words   = words
            self._forward_plan_write(held)

    def _forward_plan_refresh(self):
        """Work the plan out again and publish it. Self-locking; never commands."""
        why_not = self._forward_plan_unavailable()
        if why_not:
            # Not a passing fault: nothing is held over from an earlier plan.
            payload = self._forward_plan_none(why_not)
            with _FORWARD_PLAN_PUBLISH_LOCK:
                if getattr(self, "_forward_plan_payload", None) == payload:
                    return                              # said already; nothing to rewrite
                self._forward_plan_payload = payload
                self._forward_plan_write(payload)
                self._publish_plan_states(payload)
            return
        tz = _london_tz()
        with self._state_lock:
            hold = None
            try:
                # The hold goes first: one that ends between the two is then simply over,
                # and the floor it had lifted is not kept for the whole plan.
                hold = self._forward_plan_hold()
                inputs, why = self._forward_plan_inputs(), "the inverter has not been read yet"
            except Exception as exc:                    # noqa: BLE001
                # A passing fault like any other: the last good plan is held, says
                # why, and gives way to "no plan" after FORWARD_PLAN_KEEP_S. Said
                # once in the log, with the error, until a plan is built again.
                if not getattr(self, "_forward_plan_inputs_fault", False):
                    self._forward_plan_inputs_fault = True
                    self.logger.warning(
                        f"[Plan] The plan ahead could not be worked out ({exc!r}). A "
                        f"plan made in the last half hour stands until it is that old. "
                        f"Nothing the battery does depends on the plan.")
                inputs, why = None, "the planner's inputs could not be put together"
            else:
                self._forward_plan_inputs_fault = False
            now   = inputs.now if inputs is not None else datetime.now(timezone.utc)
            owner = self._forward_plan_owner(hold, tz, now)
            # For an older plan kept on show that was made without this hold in it.
            bare  = self._forward_plan_owner(None, tz, now)
            if inputs is None:
                plan = _forward_plan.Plan(made_at=now, stopped=why,
                                          no_sale_until=hold.until if hold else None)
            else:
                plan = _forward_plan.build(inputs, FORWARD_PLAN_HOURS,
                                           later_pv=self._forward_plan_later_pv(),
                                           hold=hold)
        payload = _forward_plan.to_dict(plan, tz)
        payload["heldBecause"] = ""
        words = (payload.get("headline") or "", list(payload.get("sentences") or []))
        self._forward_plan_aside(payload, words, owner if plan.available else "")
        payload["standingAside"] = owner
        # A missed reading or a late forecast must not blank a plan that was good
        # a few minutes ago: the older plan stands, and says why. A plan refused
        # because the tariff is no longer Flux, or the strategy is not
        # commissioned, is not a passing fault and is not held over.
        passing = inputs is None or (inputs.enabled and inputs.commissioned
                                     and inputs.tariff_verified)
        with _FORWARD_PLAN_PUBLISH_LOCK:
            held = getattr(self, "_forward_plan_payload", None)
            if not plan.available and passing and held and held.get("available"):
                age = time.time() - float(getattr(self, "_forward_plan_at", 0.0) or 0.0)
                if 0 <= age <= FORWARD_PLAN_KEEP_S:
                    # The held plan says who has the inverter NOW, in its words as
                    # well as in standingAside, so it cannot disagree with itself.
                    held = dict(held)
                    held["heldBecause"] = plan.stopped
                    same = held.get("noSaleUntil") == payload.get("noSaleUntil")
                    self._forward_plan_aside(held, getattr(self, "_forward_plan_words", None),
                                             owner if same else bare)
                    self._forward_plan_payload = held
                    self._forward_plan_write(held)
                    self._publish_plan_states(held)
                    return
            self._forward_plan_payload = payload
            if plan.available:
                self._forward_plan_at    = time.time()
                self._forward_plan_words = words
            self._forward_plan_write(payload)
            self._publish_plan_states(payload)

    def _forward_plan_hold(self):
        """The supervisor standing aside after a power cut, for the plan, or None.

        It stands aside for the whole four hours (_flux_other_owner), so the plan sells
        nothing before they are up. The planner's floor is lifted for the same time. That
        changes no decision, as the supervisor makes none until then, but a plan of 24
        hours kept it all night and lost the evening's sale (22-12-2026).
        """
        # The end first: it only reads, where _power_cut_window_active clears a bad value.
        end = self._power_cut_lockout_end()
        if end is None or not self._power_cut_window_active():
            return None
        return _forward_plan.Hold(until=end.replace(second=0, microsecond=0),
                                  floor_pct=self._flux_planner_floor_pct(power_cut=False),
                                  release_pct=self._power_cut_lockout_soc_floor())

    def _forward_plan_owner(self, hold, tz, now):
        """Who has the inverter now, in the plan's words, with the time a power cut's
        hold ends. A storm warning keeps the supervisor off after that for as long as
        it stands, and nothing here knows when it ends, so then no time is given."""
        owner = self.store.get("flux_owner_reason") or ""
        if hold is None or owner != FLUX_OWNER_POWER_CUT:
            return owner
        level = self.store.get("storm_level")
        if _storm_level_active(level):
            return f"{owner}, and a storm warning ({level}) stands as well"
        return f"{owner} until {_forward_plan.spoken_time(hold.until, tz, now)}"

    @staticmethod
    def _forward_plan_aside_words(owner):
        """(what goes before the headline, the sentence that goes second) while
        `owner` has the inverter."""
        known = f"{FLUX_OWNER_POWER_CUT} until "
        if owner.startswith(known):
            # The plan has this hold in it, so it is what happens from now on, not
            # what happens once the hold ends. Short, for the 255 of planSummary.
            return (f"No Flux sale until {owner[len(known):]}, because of a power cut. ",
                    f"Right now the Flux controller is standing aside: {owner}. "
                    f"The plan allows for that.")
        return (f"Standing aside for now: {owner}. Then: ",
                f"Right now the Flux controller is standing aside: {owner}. "
                f"The plan is what it does once that ends.")

    @classmethod
    def _forward_plan_own_words(cls, payload):
        """(headline, sentences) of a saved plan as the plan gave them, or None.

        _forward_plan_aside undone, so the words for whatever had the inverter
        before a restart do not stay on the plan once it has let go.
        """
        headline  = str(payload["headline"])
        sentences = [str(s) for s in payload["sentences"]]
        owner     = payload.get("standingAside") or ""
        if owner:
            before, aside = cls._forward_plan_aside_words(owner)
            if not headline.startswith(before) or aside not in sentences:
                return None
            headline = headline[len(before):]
            sentences.remove(aside)
        return headline, sentences

    @classmethod
    def _forward_plan_aside(cls, payload, words, owner):
        """Put the plan's own words into `payload`, with who has the inverter now.

        `words` is (headline, sentences) as the plan gave them, before any
        standing-aside wording. The plan is what the Flux controller does once it
        has the inverter; while something else has it, that is said where the
        plan is read. With no `words` the payload's words are left as they are.
        """
        payload["standingAside"] = owner
        if not words:
            return
        headline, sentences = words[0], list(words[1])
        if owner:
            before, aside = cls._forward_plan_aside_words(owner)
            sentences = sentences[:1] + [aside] + sentences[1:]
            headline  = before + headline
        payload["headline"]  = headline
        payload["sentences"] = sentences

    @staticmethod
    def _plan_summary_text(headline, limit=255):
        """The headline, cut at a word and marked when it is too long for a state."""
        text = str(headline or "")
        if len(text) <= limit:
            return text
        return text[:limit - 3].rsplit(" ", 1)[0] + "..."

    def _forward_plan_write(self, payload):
        """forward_plan.json, for anything that would rather read a file."""
        try:
            _atomic_write_json(os.path.join(self.data_dir, FORWARD_PLAN_FILE), payload)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Plan] could not write {FORWARD_PLAN_FILE}: {exc}")

    @staticmethod
    def _forward_plan_none(why):
        """The payload for "no plan", with the reason. Same keys as a plan."""
        return {"version": 1, "available": False, "slots": [], "runs": [],
                "summary": None, "standingAside": "", "heldBecause": "",
                "stopped": why, "headline": f"No plan: {why}.",
                "sentences": [f"There is no plan at the moment: {why}."]}

    def get_dashboard_plan(self):
        """The /api/plan payload: the plan as last worked out (forward_plan.to_dict),
        with `standingAside` (who else has the inverter now, or "") and
        `heldBecause` (why a newer plan could not be made, or "")."""
        payload = getattr(self, "_forward_plan_payload", None)
        if payload:
            return payload
        return self._forward_plan_none("the plan has not been worked out yet")

    def _publish_plan_states(self, payload):
        """The plan's headline facts as Battery Manager states. Written only when
        a value has changed, so a plan redone every five minutes is not a row in
        the history every five minutes."""
        dev = self._find_device("batteryManager")
        if not dev:
            return
        head = payload.get("summary") or {}
        if payload.get("available") and head:
            full = ("full now" if head.get("fullNow")
                    else head.get("fullAtLocal") or "not in this plan")
            wanted = {
                "planSummary":          self._plan_summary_text(payload.get("headline")),
                "planBatteryFullAt":    full,
                "planBatteryLowestAt":  str(head.get("lowestAtLocal") or ""),
                # Whole percent: the tenths move with every plan and mean nothing.
                "planBatteryLowestPct": int(round(float(head.get("lowestPct") or 0.0))),
            }
        else:
            # No plan: the words say so and the times are blank. -1 stands for
            # "no figure", because an Integer state cannot be empty and 0% is a
            # real battery level.
            wanted = {
                "planSummary":          self._plan_summary_text(payload.get("headline")),
                "planBatteryFullAt":    "",
                "planBatteryLowestAt":  "",
                "planBatteryLowestPct": -1,
            }
        states = [{"key": key, "value": value} for key, value in wanted.items()
                  if key in dev.states and dev.states[key] != value]
        if states:
            dev.updateStatesOnServer(states)

    def _cover_track_factor(self):
        """Today's PV tracking with no lower limit, for the Axle cover (5.125.4).

        The manager's factor stops at 0.6 so a dark morning cannot write off the
        afternoon. For the cover that limit is the wrong way round: on a day
        forecast at 34 kWh that brought 6, it still counted on about 20, bought
        too little and left the house on the grid after the event. The same
        accumulators and weighting, and the same "1.0 until there is enough to
        judge" and partial-day rules as the manager's factor.
        """
        if self.store.get("pv_track_date") != _local_today_str():
            return 1.0
        if self.store.get("pv_track_ratio") is None:
            return 1.0
        factor, _ratio = _pv_tracking_factor(self.store.get("pv_track_actual_kwh", 0.0),
                                             self.store.get("pv_track_forecast_kwh", 0.0),
                                             min_factor=0.0)
        return factor
