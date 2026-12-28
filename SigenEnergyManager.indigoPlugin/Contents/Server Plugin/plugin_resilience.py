#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_resilience.py
# Description: The storm, power-cut and export-lockout methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5; Claude Opus 5.6 (5.157.2)
# Date:        28-12-2026
# Version:     1.0

"""The storm, power-cut and export-lockout methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 4 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(ResilienceMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_resilience.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class ResilienceMixin:
    def _power_cut_lockout_soc_floor(self):
        """SOC floor (%) above which export resumes during the post-cut lockout.
        Reads the powerCutLockoutSocFloor pref, guarded, defaulting to the
        POWER_CUT_LOCKOUT_SOC_FLOOR constant."""
        return _as_float(self.pluginPrefs.get("powerCutLockoutSocFloor"),
                         POWER_CUT_LOCKOUT_SOC_FLOOR)

    def _power_cut_lockout_min_soc(self):
        """SOC floor (%) below which the solar-refill release never applies.
        Reads the powerCutLockoutMinSocPct pref, guarded, defaulting to the
        POWER_CUT_LOCKOUT_MIN_SOC_PCT constant."""
        return _as_float(self.pluginPrefs.get("powerCutLockoutMinSocPct"),
                         POWER_CUT_LOCKOUT_MIN_SOC_PCT)

    def _storm_export_release_pct(self):
        """SOC (%) at/above which the storm override stops suppressing export.
        Reads the stormExportReleasePct pref, guarded, defaulting to the
        STORM_EXPORT_RELEASE_PCT constant. Never allowed below the active storm
        reserve target — the caller clamps with max(release, override_soc)."""
        return _as_float(self.pluginPrefs.get("stormExportReleasePct"),
                         STORM_EXPORT_RELEASE_PCT)

    def _storm_release_now_pct(self):
        """The level from which export runs under the storm warning in force, or None
        with no warning. For what is shown: _apply_storm_override decides by the same
        sum, and a test holds the two together (5.154.3)."""
        level = self.store.get("storm_level")
        if level not in ("yellow", "amber", "red"):
            return None
        return max(self._storm_export_release_pct(),
                   STORM_SOC_YELLOW if level == "yellow" else STORM_SOC_AMBER)

    def _newest_power_restore(self, *saved):
        """The latest of the `saved` grid-restored times, or "" when none can be read.

        A blank is skipped, and a value that is not a time is skipped with a warning.
        No time zone means UTC, as the window reads it. A time still to come counts as
        now: the Mac may have started with its clock behind, so the hold runs its full
        length from this start, and no longer however far ahead the time was.
        """
        now    = datetime.now(timezone.utc)
        newest = None
        for text in saved:
            if not text:
                continue
            try:
                when = datetime.fromisoformat(text)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                ahead = when > now
            except (ValueError, TypeError, OverflowError) as exc:
                log(f"[PowerCut] Ignoring a saved grid-restored time, {text!r}: {exc}",
                    level="WARNING")
                continue
            if ahead:
                log(f"[PowerCut] The saved grid-restored time {text} is ahead of this "
                    f"Mac's clock, so it is counted as now", level="WARNING")
                when, text = now, now.isoformat()
            if newest is None or when > newest[0]:
                newest = (when, text)
        return newest[1] if newest else ""

    def _reseed_power_cut_hold(self, data, path):
        """Settle the grid-restored time at startup, from the pref and the saved file.

        _resolve_export_lockout reads the PREF, so it is reseeded here and the hold
        survives a non-graceful stop. After one, the pref on disk can be an EARLIER
        cut's, so the newest usable time wins. Whichever copy differs is written to
        disk now: a time counted as now must be found there by the next start, or each
        restart would begin the four hours again. `data` is the file as just read, so
        writing it back changes that one field.
        """
        restored = self._newest_power_restore(self.pluginPrefs.get("powerRestoredTime", ""),
                                              data.get("power_restored_time"))
        if restored != self.pluginPrefs.get("powerRestoredTime", ""):
            self.pluginPrefs["powerRestoredTime"]  = restored
            self.store["power_cut_lockout_active"] = self._power_cut_window_active()
            _save_prefs_now(self, "The time the grid came back")
        if restored != (data.get("power_restored_time") or ""):
            data["power_restored_time"] = restored
            try:
                _atomic_write_json(path, data)
            except Exception as exc:                            # noqa: BLE001
                log(f"[PowerCut] Could not write the grid-restored time to {path}: {exc}",
                    level="WARNING")

    def _power_cut_window_active(self):
        """True while inside the POWER_CUT_LOCKOUT_HOURS window after a restore.

        The window is purely time-based (decoupled from the export pref) so the
        cleared-event fires on real expiry, not immediately when export happens to
        be disabled.

        Defensive parsing: a hand-edited or corrupt pluginPrefs value (naive ISO,
        garbage string, or wrong type) must NEVER fail-open and let export resume
        during the lockout window. On parse failure we clear the bad value (so it
        doesn't block forever) and resume normal operation.

        Extracted from _resolve_export_lockout in v5.50.0 so _evaluate_manager_impl
        can cheaply ask "are we in a lockout?" before deciding whether the extra
        energy-balance calculation for the solar-refill release is worth doing.
        """
        prt_str = self.pluginPrefs.get("powerRestoredTime", "")
        if not prt_str:
            return False
        try:
            power_restored = datetime.fromisoformat(prt_str)
            if power_restored.tzinfo is None:
                power_restored = power_restored.replace(tzinfo=timezone.utc)
            hours_since = (datetime.now(timezone.utc) - power_restored).total_seconds() / 3600.0
            return hours_since < POWER_CUT_LOCKOUT_HOURS
        except (ValueError, TypeError, AttributeError) as exc:
            log(
                f"[PowerCut] Bad powerRestoredTime in prefs ({exc!r}) - "
                f"clearing and resuming normal operation",
                level="WARNING",
            )
            self.pluginPrefs["powerRestoredTime"] = ""
            return False

    def _resolve_export_lockout(self, soc_pct=None, balance=None):
        """Apply the post-power-cut export lockout (returns export_enabled bool).

        For POWER_CUT_LOCKOUT_HOURS after the grid is restored, export is held
        off as a precaution — BUT only while SOC is below
        POWER_CUT_LOCKOUT_SOC_FLOOR. At/above the floor export resumes so
        flood-prevention can shed surplus and we don't clip solar by letting a
        near-full battery hit 100%. The `power_cut_lockout_active` store flag
        tracks the time WINDOW (so the cleared-event fires once on expiry, not
        when SOC merely crosses the floor); `power_cut_export_suppressed` tracks
        whether export is actually held off right now.

        v5.50.0 adds a SECOND, strictly-additional release condition: pass the
        current SufficiencyBalance as `balance` and export also resumes once
        today's own remaining solar comfortably refills the battery to the floor
        by itself (see _solar_refill_releases_lockout). Omitting `balance` — as
        every pre-5.50 caller did — reproduces the old behaviour exactly.

        Side effects: updates the store flags and fires the
        `powerCutLockoutCleared` trigger event when the window expires.
        """
        export_pref   = bool(self.pluginPrefs.get("exportEnabled", False))
        within_window = self._power_cut_window_active()

        # SOC floor: within the window, suppress export only while SOC is low AND
        # export is actually enabled (nothing to suppress otherwise).
        soc_val = None
        try:
            if soc_pct is not None:
                soc_val = float(soc_pct)
        except (TypeError, ValueError):
            soc_val = None
        soc_floor  = self._power_cut_lockout_soc_floor()
        locked_out = _export_locked_out(within_window, soc_val, soc_floor)

        # Solar-refill release. Only consulted while the SOC floor would otherwise
        # hold export off, and only when the caller supplied a balance — so it can
        # release EARLIER than the floor but never hold longer.
        solar_release = False
        if locked_out and balance is not None:
            cap_kwh = _as_float(self.pluginPrefs.get("batteryCapacityKwh"), 35.04)
            solar_release = _solar_refill_releases_lockout(
                is_daytime          = bool(getattr(balance, "is_daytime", False)),
                soc_pct             = soc_val,
                min_soc_pct         = self._power_cut_lockout_min_soc(),
                battery_kwh         = float(getattr(balance, "battery_kwh", 0.0)),
                floor_kwh           = soc_floor / 100.0 * cap_kwh,
                remaining_solar_kwh = float(getattr(balance, "remaining_solar_kwh", 0.0)),
                home_to_dusk_kwh    = float(getattr(balance, "remaining_home_to_dusk_kwh", 0.0)),
            )

        suppressed     = export_pref and locked_out and not solar_release
        export_enabled = export_pref and not suppressed
        self.store["power_cut_solar_release"] = bool(within_window and solar_release)

        # One-shot INFO when export first resumes mid-window, naming WHICH rule
        # released it — this line is what explains the behaviour in the event log
        # months later. soc_val is formatted defensively: export_pref=False makes
        # suppressed False regardless of SOC, so this can be reached with an
        # unknown SOC.
        prev_suppressed = bool(self.store.get("power_cut_export_suppressed", False))
        if within_window and prev_suppressed and not suppressed:
            soc_str = f"{soc_val:.0f}%" if soc_val is not None else "unknown"
            if solar_release:
                surplus = (float(getattr(balance, "remaining_solar_kwh", 0.0))
                           - float(getattr(balance, "remaining_home_to_dusk_kwh", 0.0)))
                log(
                    f"[PowerCut] SOC {soc_str} - today's solar refills the "
                    f"{soc_floor:.0f}% reserve on its own ({surplus:.1f} kWh surplus "
                    f"to dusk), so export re-enabled during lockout to protect solar",
                )
            else:
                log(
                    f"[PowerCut] SOC {soc_str} at or above the {soc_floor:.0f}% "
                    f"floor - export re-enabled during lockout to protect solar",
                )
        self.store["power_cut_export_suppressed"] = suppressed

        # Detect lockout-window-cleared transition for the Indigo trigger event.
        # Tied to the WINDOW (not the SOC override) so it fires once on expiry.
        prev_lockout = bool(self.store.get("power_cut_lockout_active", False))
        if prev_lockout and not within_window:
            log("[PowerCut] Export lockout cleared - normal operation resumed")
            self.store["power_cut_lockout_active"] = False
            self._trigger_event("powerCutLockoutCleared")
        else:
            self.store["power_cut_lockout_active"] = within_window

        return export_enabled

    def _apply_storm_override(self, snapshot, soc_pct):
        """Raise dawn target and suppress exports during active storm warnings.

        Export is suppressed ONLY while the battery is still filling toward the
        storm reserve (SOC below the release point). At/above the release point
        the reserve is banked, so holding export off achieves nothing for
        resilience and merely rams the battery to 100% (charge takes priority
        over export in self-consumption), clipping all PV above the DNO export
        cap. Releasing lets Solar Overflow resume — throttling the charge and
        pushing surplus to grid so the battery creeps up with headroom rather
        than slamming full and curtailing. Mirrors the post-cut lockout floor.
        """
        storm_level = self.store.get("storm_level", "none")
        if storm_level in ("amber", "red"):
            override_soc = STORM_SOC_AMBER
        elif storm_level == "yellow":
            override_soc = STORM_SOC_YELLOW
        else:
            self.store["storm_override_logged_level"] = None
            self.store["storm_export_suppressed"]     = False
            snapshot.storm_active                     = False
            return

        snapshot.dawn_target_pct = max(snapshot.dawn_target_pct, override_soc)
        # v5.51.0: restore the 100% solar-overflow charge target for the duration. A
        # storm is the one time a genuinely full battery is worth clipping for. The
        # pacing stays lazy even then — if the day's own solar reaches 100% unaided,
        # required_charge stays small and nothing is force-charged out of export, which
        # is CliveS's explicit constraint: don't ram the battery full ahead of a storm
        # when the sun was going to do it anyway.
        snapshot.storm_active = True

        # Release point can never sit below the active reserve target — below the
        # target we genuinely want max charge (overflow off) to fill fast for a cut.
        try:
            soc_val = float(soc_pct)
        except (TypeError, ValueError):
            soc_val = 0.0   # unknown SOC — fail safe: keep export suppressed
        release_pct = max(self._storm_export_release_pct(), override_soc)
        suppress    = soc_val < release_pct
        if suppress:
            snapshot.export_enabled = False

        # Log on storm-level change OR when the release point first lets export
        # resume mid-storm, so the event log explains why export is running while
        # a warning is active. Both are state changes, not a 60s heartbeat.
        prev_suppressed = bool(self.store.get("storm_export_suppressed", False))
        level_changed   = self.store.get("storm_override_logged_level") != storm_level
        if level_changed:
            log(
                f"[Storm] Storm override active (level={storm_level}): dawn target "
                f"raised to {snapshot.dawn_target_pct:.0f}%, export "
                f"{'suppressed' if suppress else f'allowed (SOC {soc_val:.0f}% >= {release_pct:.0f}% release)'}"
            )
            self.store["storm_override_logged_level"] = storm_level
        elif prev_suppressed and not suppress:
            log(
                f"[Storm] SOC {soc_val:.0f}% >= {release_pct:.0f}% release point - "
                f"export re-enabled during storm to protect solar (reserve already banked)"
            )
        self.store["storm_export_suppressed"] = suppress

    def _resolve_powercut_email(self):
        """Return the power-cut email recipient, preferring IndigoSecrets.py
        (POWERCUT_EMAIL) over the powerCutEmailRecipient PluginConfig field.
        Returns '' when neither is set (email is then skipped)."""
        return (POWERCUT_EMAIL or self.pluginPrefs.get("powerCutEmailRecipient", "") or "").strip()

    def _power_cut_lockout_end(self):
        """When the export lockout expires (UTC), or None if none is armed.

        Read from the SAME pluginPrefs["powerRestoredTime"] the lockout window
        itself uses, so the time quoted in the alert and in the plan ahead cannot
        drift from the time export actually resumes.
        """
        prt_str = self.pluginPrefs.get("powerRestoredTime", "")
        if not prt_str:
            return None
        try:
            restored = datetime.fromisoformat(prt_str)
            if restored.tzinfo is None:
                restored = restored.replace(tzinfo=timezone.utc)
            return restored.astimezone(timezone.utc) + timedelta(hours=POWER_CUT_LOCKOUT_HOURS)
        except (ValueError, TypeError, AttributeError, OverflowError):
            return None

    def _power_cut_lockout_end_local(self):
        """The time the export lockout expires, as a person says it ("3:33pm"), or ""
        if none is armed.

        The caller arms the lockout (and writes the pref) before sending the
        restore alert, so it is already there.
        """
        end = self._power_cut_lockout_end()
        return _clock_words(_to_london(end)) if end is not None else ""

    def _power_cut_status_lines(self, kind):
        """Build the detail paragraphs for a power-cut alert. Returns a list.

        Each paragraph is independent and is simply omitted when the readings
        behind it are missing, so a dropped Modbus register costs one line rather
        than the whole message.
        """
        lines = []
        data  = getattr(self, "latest_inverter_data", None) or {}

        soc      = _as_float(data.get("batterySoc"), None)
        home_w   = _as_float(data.get("homePowerWatts"), None)
        capacity = _as_float(self.pluginPrefs.get("batteryCapacityKwh"), BATTERY_CAPACITY_KWH)
        floor    = _as_float(self.pluginPrefs.get("batteryHealthCutoff"), 1.0)

        # Battery + load + how long that lasts.
        if soc is not None:
            stored = soc / 100.0 * capacity
            # Whole sentences (review 06-12-2026, finding 41): this read
            # "Battery 74% (25.9 kWh stored), the house is drawing 647 W, ...".
            line = (f"The battery is at {soc:.0f}%, which is "
                    f"{_plain_number(stored, 1)} kWh stored")
            if home_w is not None:
                line += f", and the house is drawing {home_w:.0f} W"
            line += "."
            runtime = _format_runtime(
                _backup_runtime_hours(soc, floor, capacity, home_w))
            if runtime:
                # Say plainly that this is at the load right now — the figure
                # moves the moment anything switches on, and on a sunny day the
                # panels stretch it a long way further.
                if kind == "lost":
                    line += f" That is enough to carry it for about {runtime} at that load."
                else:
                    line += (f" That would give about {runtime} of backup at that "
                             f"load if the power goes again.")
            lines.append(line)

        # What export is doing now the grid is back, and which way the solar rule
        # is currently pointing. Worked out here rather than left as a conditional
        # — the reader wants to know whether it applies to them today.
        if kind != "lost":
            end     = self._power_cut_lockout_end()
            lockout = _lockout_message(
                export_enabled    = bool(self.pluginPrefs.get("exportEnabled", False)),
                lockout_end_local = self._power_cut_lockout_end_local(),
                soc_floor_pct     = self._power_cut_lockout_soc_floor(),
                outlook           = self._solar_refill_outlook(soc),
                flux_sale         = (_flux_sale_after_cut(
                                         _to_london(end), _london_now(),
                                         _storm_level_active(self.store.get("storm_level")))
                                     if end and self._flux_enabled() else ""),
                min_soc_pct       = self._power_cut_lockout_min_soc(),
                storm_release_pct = self._storm_release_now_pct(),
            )
            if lockout:
                lines.append(lockout)
        return lines

    def _send_power_cut_notification(self, kind, detail="", outage_seconds=None):
        """Alert on a grid-status transition via Pushover + email.

        kind     — "lost" when mains power drops (house islands onto the battery)
                   or "restored" when it returns.
        detail   — the off-grid mode string on loss (e.g. "Off-grid (auto)"). On
                   a restore it is the caller's log suffix and is not used here.
        outage_seconds — how long the cut lasted, on a restore; None when the
                   start was not recorded, and the message then gives no length.

        Both channels carry the SAME full body: battery level, what the house is
        drawing, how long the battery would carry it, and — on a restore — what
        the export lockout is doing and both ways out of it. These are the two
        messages read on a phone during an outage, so everything needed to judge
        the situation goes in them rather than in a log nobody opens at the time.

        Every figure is optional. A line whose numbers are missing is left out
        rather than printed as a dash or a zero, so a partial Modbus read can
        never dress a guess up as a reading.

        Pushover is sent at normal priority so it honours the configured quiet
        hours. Both sends are best-effort: a failure (most likely when the outage
        also took the broadband down) is logged and swallowed so the poll loop
        never dies — the alert then lands once connectivity returns.
        """
        if not self.pluginPrefs.get("powerCutNotify", True):
            return

        # Review 06-12-2026 (findings 27 and 41): the title carries the answer,
        # the time is said as a person says it and the text is ASCII.
        title, head = _power_cut_alert_text(
            kind, _london_now(),
            off_grid_status=detail if kind == "lost" else "",
            outage_seconds=outage_seconds)

        paragraphs = [head]
        try:
            paragraphs.extend(self._power_cut_status_lines(kind))
        except Exception as exc:
            # The headline is the part that matters. Never let a missing reading
            # or a bad pref stop the alert going out.
            log(f"[PowerCut] Could not build notification detail: {exc!r}",
                level="WARNING")
        message = _ascii_plain("\n\n".join(paragraphs))
        title   = _ascii_plain(title)

        # Pushover — normal priority, so quiet hours are respected.
        try:
            self._send_pushover(title, message, priority="0")
        except Exception as exc:
            log(f"[PowerCut] Pushover notify failed: {exc}", level="WARNING")

        # Email via the Email+ SMTP device (best-effort — needs connectivity).
        recipient = self._resolve_powercut_email()
        if recipient:
            try:
                indigo.server.sendEmailTo(recipient, subject=title, body=message)
                log(f"[PowerCut] Email sent to {recipient}")
            except Exception as exc:
                log(f"[PowerCut] Email to {recipient} failed: {exc}", level="WARNING")
        else:
            log("[PowerCut] No email recipient configured - email step skipped")

    def _start_storm_watch(self):
        """Run one storm check on a worker. False while one is still running,
        so the tick tries again at its next pass and checks never stack up.

        Each feed is given up on after storm_watch.FEED_DEADLINE_S, so a worker
        cannot stay alive for ever and stop every later check from starting.
        """
        worker = getattr(self, "_storm_worker", None)
        if worker is not None and worker.is_alive():
            return False
        worker = threading.Thread(target=self._storm_watch_worker,
                                  name="SigenStormWatch", daemon=True)
        self._storm_worker = worker
        worker.start()
        return True

    def _storm_watch_worker(self):
        try:
            self._check_storm_watch()
        except Exception as exc:                        # noqa: BLE001
            log(f"[Storm] The storm check stopped on a fault, so the storm level "
                f"is as it was. It runs again at the next check. The fault was "
                f"{exc!r}.", level="ERROR")

    # How long a storm check waits for one already running before it gives up:
    # two feeds, each given up on after storm_watch.FEED_DEADLINE_S (30 s), and
    # a margin.
    STORM_CHECK_WAIT_S = 90.0

    def _check_storm_watch(self):
        """One storm check, start to finish, and only one at a time.

        Batch H, point 12. The tick runs this on a worker (_start_storm_watch),
        whose guard stops a second WORKER and nothing else. A check called
        directly could run beside the worker (no menu does so today, though this
        docstring used to say one did), and the two could finish in either
        order: the slower one then wrote its older answer over the newer one,
        so a warning just raised could be put back to none. Every check now
        takes its turn here, whoever calls it: one that finds another running
        waits for it and then reads the feeds afresh, so the results are always
        applied in the order the feeds were read. It does not wait for ever: a
        check still running after STORM_CHECK_WAIT_S is left to finish and this
        one is not made.

        NEVER call it holding _state_lock: it reads the network, and it would
        wait here for a worker that is itself waiting for that lock.
        """
        gate = self.__dict__.setdefault("_storm_check_gate", threading.Lock())
        wait_s = _as_float(getattr(self, "STORM_CHECK_WAIT_S", None), 90.0)
        if not gate.acquire(timeout=max(0.0, wait_s)):
            log(f"[Storm] Another storm check was still running after "
                f"{wait_s:.0f} seconds, so this one was not made. The storm level "
                f"is whatever that check leaves it.", level="WARNING")
            return
        try:
            self._check_storm_watch_once()
        finally:
            gate.release()

    def _check_storm_watch_once(self):
        """
        Poll the MeteoAlarm CAP feed for incoming wind/storm risk covering the
        configured site.  Updates self.store['storm_level'] and sends a Pushover
        alert when the level escalates.  Sends an all-clear when it drops to 'none'.

        Reads the feeds with no lock held and merges under _state_lock. Called
        only by _check_storm_watch, which lets one check run at a time.
        """
        loc_name = self.pluginPrefs.get("siteLocationName") or "your area"
        site_lat = (SITE_LATITUDE if SITE_LATITUDE is not None
                    else _as_float(self.pluginPrefs.get("siteLatitude"), None))
        site_lon = (SITE_LONGITUDE if SITE_LONGITUDE is not None
                    else _as_float(self.pluginPrefs.get("siteLongitude"), None))
        if site_lat is None or site_lon is None:
            # 5.117.0: no position anywhere means no storm check. This used to
            # fall back to coordinates baked into storm_watch.py, so a user with
            # none set got warnings for somebody else's area. One line per run.
            if not self.store.get("storm_no_position_logged"):
                self.store["storm_no_position_logged"] = True
                log("[Storm] Storm check skipped - it needs your site latitude and "
                    "longitude in Plugins > Sigenergy Manager > Configure")
            return
        self.store["storm_no_position_logged"] = False
        try:
            ma_level, ma_reason = check_storm_level(site_lat, site_lon, loc_name)
        except Exception as exc:
            log(f"[Storm] check_storm_level() raised: {exc}", level="WARNING")
            return

        # v5.133.0: the Met Office is a second source. MeteoAlarm can lag it (24-Oct-2026:
        # an amber for County Durham was on the Met Office page at 08:43 and absent from
        # MeteoAlarm), so the higher of the two is used and a disagreement is logged.
        mo = None
        mo_region = str(self.pluginPrefs.get("metOfficeRegion", MET_OFFICE_REGION_DEFAULT) or "").strip()
        if mo_region:
            try:
                mo = check_met_office_level(mo_region)
            except Exception as exc:
                mo = (None, f"Met Office check raised: {exc}")
            mo_level = mo[0]
            if mo_level is None:
                # Silent here, the storm level would read as MeteoAlarm alone with no sign
                # that the second source had failed.
                log(f"[Storm] Met Office check unreadable, using MeteoAlarm alone: {mo[1]}",
                    level="WARNING")
            if mo_level is not None and ma_level is None:
                # 5.152.4: MeteoAlarm giving no answer is not a disagreement, and the
                # Met Office level stands on its own. Say so once, at the ordinary
                # level, and warn only when it has gone on for STORM_MA_WARN_AFTER
                # checks in a row, because a feed that stays dead would otherwise
                # never show (the other source keeps the level known).
                run = int(self.store.get("storm_ma_unreadable_run") or 0) + 1
                self.store["storm_ma_unreadable_run"] = run
                self.store["storm_disagree_logged"] = ""
                if run == 1:
                    log(f"[Storm] MeteoAlarm could not be read this time, so the Met Office "
                        f"level for {mo_region} ({mo_level.upper()}) is used alone: {ma_reason}")
                elif run == STORM_MA_WARN_AFTER:
                    log(f"[Storm] MeteoAlarm has not been readable for {run} checks in a row, "
                        f"so the Met Office level for {mo_region} ({mo_level.upper()}) is "
                        f"used alone: {ma_reason}", level="WARNING")
            elif mo_level is not None and mo_level != ma_level:
                self.store["storm_ma_unreadable_run"] = 0
                pair = f"{ma_level}/{mo_level}"
                if self.store.get("storm_disagree_logged") != pair:
                    self.store["storm_disagree_logged"] = pair
                    log(f"[Storm] The sources disagree for {mo_region}: Met Office says "
                        f"{mo_level.upper()}, MeteoAlarm says {str(ma_level or 'unreadable').upper()}. "
                        f"Using the higher level. MeteoAlarm can lag the Met Office.",
                        level="WARNING")
            else:
                self.store["storm_disagree_logged"] = ""
                if ma_level is not None:
                    self.store["storm_ma_unreadable_run"] = 0

        new_level, reason = _combine_storm_sources((ma_level, ma_reason), mo)

        with self._state_lock:   # v5.45.0: poll unlocked, merge locked
            self._apply_storm_result(new_level, reason)

    def _apply_storm_result(self, new_level, reason):
        """Merge a MeteoAlarm poll result. Caller holds the lock."""
        # Read here, not from the caller. The v5.45.0 locking restructure split
        # this method out of _check_storm_watch and left loc_name behind in it,
        # so the yellow-escalation and all-clear alerts — the two bodies that
        # quote it — raised NameError instead of sending. Worse than the missing
        # alert: storm_alerted_level is only written AFTER a successful send, so
        # a failed all-clear left it stuck at the old level and every later
        # storm at or below that level was then judged "already alerted" and
        # stayed silent. Latent since 02-Jul-2026 — no storm has hit since.
        loc_name      = self.pluginPrefs.get("siteLocationName") or "your area"
        prev_level    = self.store.get("storm_level", "none")
        alerted_level = self.store.get("storm_alerted_level", "none")

        if new_level is None:
            # Poll FAILED (feed unreachable / XML unparseable / schema drift) —
            # that is "unknown", not all-clear. Hold the previous level so a flaky
            # internet connection mid-storm (the likeliest time for one) cannot
            # drop an active storm reserve and send a false "risk has passed"
            # push. After STORM_POLL_FAIL_LIMIT consecutive failures decay to
            # "none" with its own notification — any real warning would have
            # expired by then, and holding a stale reserve forever against a
            # permanently-changed feed would be its own failure mode.
            fails = self.store.get("storm_poll_failures", 0) + 1
            self.store["storm_poll_failures"] = fails
            owed = self.store.get("storm_feed_lost_owed") or ""
            if prev_level == "none" and owed and alerted_level != "none":
                # THE "FEED LOST" MESSAGE THAT DID NOT GO (audit of batch D). It was
                # tried once, at the poll that released the reserve; by the next
                # poll the level read "none", so the branch below was never
                # entered again and nobody was told until the feed came back. It
                # is now tried at every failed poll until it goes, the rule every
                # other storm message follows.
                log(f"[Storm] The feeds are still not answering ({reason}). The message "
                    f"about the released {owed} reserve did not go before, so it is "
                    f"tried again.", level="WARNING")
                _storm_feed_lost_message(self, owed)
                return
            if prev_level != "none" and fails >= STORM_POLL_FAIL_LIMIT:
                log(
                    f"[Storm] Feed unavailable for {fails} consecutive polls - "
                    f"releasing the held '{prev_level}' storm reserve (any real "
                    f"warning has likely expired). Last error: {reason}",
                    level="WARNING",
                )
                self.store["storm_level"] = "none"
                if alerted_level != "none":
                    # The mark moves only when the message went (finding 40). Left
                    # where it is, the message is tried again at each failed poll
                    # (above), or the all-clear below sends once the feed is back.
                    _storm_feed_lost_message(self, prev_level)
            else:
                held = (f" - holding level '{prev_level}'"
                        if prev_level != "none" else "")
                log(f"[Storm] Poll failed ({fails} consecutive): {reason}{held}",
                    level="WARNING")
            return

        self.store["storm_poll_failures"] = 0
        self.store["storm_level"] = new_level
        # The feed answers again, so a "feed lost" message still owed is no longer
        # the news: the all-clear or the new warning below is.
        self.store["storm_feed_lost_owed"] = ""

        # Log-on-change only — the 2-hourly no-change poll was producing ~24
        # heartbeat lines/day.  The reason line goes through log() (not raw
        # indigo.server.log) so it keeps the timestamp/file-mirror convention.
        if new_level != prev_level:
            log(f"[Storm] The storm warning level is now {new_level}; it was {prev_level}.")
            log(f"[Storm] The feed says: {reason}")
        elif new_level != "none":
            # Active warning — keep the reason visible on each poll so an
            # in-progress storm still leaves a trail, without the 'none' noise.
            log(f"[Storm] The storm warning level is still {new_level}. "
                f"The feed says: {reason}")

        # Severity indices for comparison
        new_idx     = STORM_LEVELS.index(new_level)    if new_level    in STORM_LEVELS else 0
        alerted_idx = STORM_LEVELS.index(alerted_level) if alerted_level in STORM_LEVELS else 0

        # A NEW WARNING AFTER AN ALL-CLEAR THAT NEVER WENT (finding 40). The mark
        # now moves only when a message is sent, so an all-clear held back by
        # quiet hours leaves it at the old level. If a new warning starts before
        # that all-clear goes, the old mark describes a warning that has ended:
        # left standing, a yellow after an unannounced end of an amber would be
        # judged already told. The mark is dropped, and the all-clear with it,
        # because it is no longer true.
        if prev_level == "none" and new_idx > 0 and alerted_idx > 0:
            self.store["storm_alerted_level"] = "none"
            alerted_idx = 0

        # Escalation: new level is more severe than the last alert sent
        if new_idx > alerted_idx:
            # Built from the warning records, never from the feed text (review
            # 06-12-2026, findings 40 and 41): the level, the hazard and the
            # start in local time, in sentences.
            reserve = STORM_SOC_YELLOW if new_level == "yellow" else STORM_SOC_AMBER
            title, body = _storm_alert_text(
                new_level, reason, loc_name, datetime.now(timezone.utc), reserve)
            priority = "0" if new_level == "yellow" else "1"   # amber and red: high
            # ONLY AFTER IT WENT (finding 40). _send_pushover returned nothing,
            # so a yellow first seen in quiet hours, or while Pushover was off,
            # was marked as told and never sent. The mark now moves only on a
            # send, so the next two-hourly poll tries again; the reserve itself
            # is engaged above whatever happens to the message.
            if self._send_pushover(title, body, priority):
                self.store["storm_alerted_level"] = new_level
                self._save_accumulators()   # persist NOW so a restart can't re-send this alert

        # De-escalation: level dropped back to none after an alert was sent
        elif new_level == "none" and alerted_idx > 0:
            if self._send_pushover(
                "The weather warning has cleared",
                f"The weather warning for {loc_name} has ended. The battery and "
                f"export are back to their normal running.",
                priority="0",
            ):
                self.store["storm_alerted_level"] = "none"
                self._save_accumulators()

    def _storm_active(self):
        """True while any Met Office or MeteoAlarm warning (yellow, amber or red) stands."""
        return _storm_level_active(self.store.get("storm_level"))

    def _owns_backup_reserve(self):
        """The plugin writes 40046 only while the Flux strategy is armed.

        An install that never arms Flux keeps whatever backup reserve its
        installer set in the app. During a verified outage the register does not
        apply, so it is left alone and is still correct when the grid returns.
        """
        return self._flux_armed() and not self._grid_outage_active()

    # ---- backup reserve (40046): one writer, and a memory of what it wrote ----

    def _note_backup_written(self, pct):
        self.store["backup_reserve_written"] = round(float(pct), 1)

    def _set_backup_reserve(self, pct):
        """Write 40046 and remember the value, so verify can tell our own
        earlier write from a register that something else changed."""
        ok = bool(self.modbus.set_backup_soc(pct))
        if ok:
            self._note_backup_written(pct)
        return ok

    def _backup_is_our_own(self, actual_pct):
        """True when the register holds the value this plugin last wrote.

        Unknown (nothing written since start) is NOT ours: a restart must not
        turn a real drift into a quiet line.
        """
        written = self.store.get("backup_reserve_written")
        if written is None:
            return False
        return abs(float(actual_pct) - float(written)) <= 0.5
