#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_devices.py
# Description: The Indigo device, variable and folder methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The Indigo device, variable and folder methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 11 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(DevicesMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_devices.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class DevicesMixin:
    def _ensure_pause_variable(self):
        """Create `sigen_manager_paused` in the Sigenergy folder if it doesn't
        already exist.  The current paused state is mirrored in.  Indigo
        variables are always strings — "true" / "false" lower-case."""
        if "sigen_manager_paused" in indigo.variables:
            # Seed the in-memory flag from the variable so a restart-while-paused
            # stays paused (the _evaluate_manager gate self-heals the device label).
            var = indigo.variables["sigen_manager_paused"]
            self.store["manager_paused"] = (
                str(var.value).strip().lower() in ("true", "1", "yes", "on", "paused")
            )
            if self.store["manager_paused"]:
                log("[Setup] Battery manager is PAUSED at startup "
                    "(sigen_manager_paused=true) - not driving the inverter until resumed.")
            return
        folder_id = self._sigenergy_folder_id()
        try:
            indigo.variable.create(
                "sigen_manager_paused",
                value="false",
                folder=folder_id,
            )
            self.store["manager_paused"] = False
            log("[Setup] Created variable 'sigen_manager_paused' - set to 'true' "
                "to pause the battery manager from anywhere in Indigo.")
        except Exception as exc:
            log(f"[Setup] Cannot create pause variable: {exc}", level="WARNING")

    def _set_device_initial_state(self, dev):
        """Write placeholder states and state image for a device on startup."""
        type_id = dev.deviceTypeId

        if type_id == "sigenergyInverter":
            # Only the CONNECTION states are seeded. batterySoc and the power
            # states are real charted numbers — writing 0s here injected a
            # phantom 0% SOC sample into SQL history and fired any user
            # SOC-threshold trigger on every restart. The states simply hold
            # their last real values until the first Modbus poll (~5-10s).
            dev.updateStatesOnServer([
                {"key": "modbusConnected",   "value": "False"},
                {"key": "lastUpdate",        "value": "Initialising..."},
            ])
            dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOff)

        elif type_id == "batteryManager":
            seed = []
            # Review 06-12-2026: only where there is nothing yet, and in the
            # words _update_manager_device uses. This used to put the internal
            # name "self_consumption" over the last real action on every start.
            try:
                has_action = bool(str(dev.states.get("currentAction", "") or "").strip())
            except Exception:                                   # noqa: BLE001
                has_action = False
            if not has_action:
                seed.append({"key": "currentAction", "value": "Self Consumption"})
            dev.updateStatesOnServer(seed + [
                {"key": "managerStatus", "value": "Initialising"},
                # currentMode (List enum) is intentionally NOT seeded here:
                # the state-list registration kicked off by
                # stateListOrDisplayStateIdChanged() is async and hasn't
                # completed at deviceStartComm time, so an immediate write
                # logs a spurious "state key not defined" ERROR. Indigo
                # registers the enum with its first Option (selfConsumption)
                # as the default, and the first evaluate tick (<=5s) writes
                # the real mode — so nothing is lost.
                {"key": "currentReason", "value": "Starting up"},
                # -1 = NOT REPORTED. Seeded here rather than left to the first
                # tick because a freshly created Integer state materialises as
                # 0, and 0 is a REAL balance meaning "you have no tokens" — a
                # claim the API has not made yet at this point in startup. The
                # gap is only seconds, but it is seconds of the state asserting
                # something false, which is the whole failure mode this -1
                # convention exists to prevent.
                {"key": "happyHourTokens", "value": -1},
                {"key": "dawnViable",    "value": ""},
                {"key": "socAtDawn",     "value": ""},
                {"key": "lastUpdate",    "value": "Initialising..."},
            ])
            dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)

        elif type_id == "solarForecast":
            # Review 02-10-2026: the kWh figures are not seeded, for the reason the
            # inverter's numbers are not. startup() has already fetched and written
            # the real forecast by now, and the next refresh is half an hour away,
            # so seeding 0.0 / "Initialising" put a false zero in SQL history on
            # every restart and showed it for thirty minutes.
            if not getattr(self, "latest_forecast_data", None):
                dev.updateStatesOnServer([
                    {"key": "forecastStatus", "value": "Initialising"},
                    {"key": "lastUpdate",     "value": "Initialising..."},
                ])
            dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)

        elif type_id == "tariffMonitor":
            dev.updateStatesOnServer([
                {"key": "tariffActive", "value": "Initialising"},
                {"key": "rateToday",    "value": ""},
                {"key": "rateTomorrow", "value": ""},
                {"key": "lastUpdate",   "value": "Initialising..."},
            ])
            dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)

        elif type_id == "axleVppMonitor":
            # Review 06-12-2026: what the plugin knows, not placeholders. A
            # restart inside an Axle window used to show idle, Standby and a
            # last export of 0.00 until the next poll, which is a false step in
            # the device's history and fires any trigger on "becomes idle". The
            # window was put back from disk before any device starts.
            dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)
            self._update_vpp_device(dev)

    def _trigger_event(self, event_id):
        """Fire all registered Indigo triggers whose pluginTypeId matches event_id.

        indigo.trigger.execute() requires a trigger object (NOT a string event ID),
        and indigo.server.fireEvent() does not exist.  We iterate self.event_triggers
        (populated by triggerStartProcessing) and fire every matching one.
        """
        fired = 0
        # A copy (review 06-12-2026): Indigo adds and removes triggers on its own
        # thread, and execute() below lets that thread run, so the live dict
        # could change size mid-loop and raise out of whatever fired the event.
        for trigger in list(self.event_triggers.values()):
            if trigger.pluginTypeId == event_id:
                try:
                    indigo.trigger.execute(trigger)
                    fired += 1
                except Exception as e:
                    log(f"[Trigger] execute failed for {event_id} (id={trigger.id}): {e}", level="ERROR")
        if fired == 0 and self.debug:
            # Not an error — user may simply have no triggers wired to this event.
            log(f"[Trigger] No triggers configured for event '{event_id}'")

    def _update_inverter_device(self, data):
        """Push Modbus data to sigenergyInverter device."""
        dev = self._find_device("sigenergyInverter")
        if not dev:
            return
        # Numeric states are written as real numbers (not str()) so Indigo's
        # built-in history records them as chartable columns. Coercion is guarded
        # via _as_int/_as_float so a missing/odd Modbus value can never crash the
        # state write. Categorical states (emsWorkMode, gridStatus, etc.) stay str.
        states = [
            {"key": "gridPowerWatts",           "value": _as_int(data.get("gridPowerWatts"), 0)},
            {"key": "gridStatus",               "value": str(data.get("gridStatus", ""))},
            # 0 only on a GENUINE off-grid status — an unmapped "Unknown (N)" read must
            # not chart a false power cut (mirrors the _poll_modbus edge detection).
            {"key": "gridOnline",               "value": 0 if str(data.get("gridStatus", "")).startswith("Off-grid") else 1},
            _num_state("batterySoc",               _as_float(data.get("batterySoc"), 0.0),            1),
            {"key": "pvPowerWatts",             "value": _as_int(data.get("pvPowerWatts"), 0)},
            {"key": "batteryPowerWatts",        "value": _as_int(data.get("batteryPowerWatts"), 0)},
            {"key": "homePowerWatts",           "value": _as_int(data.get("homePowerWatts"), 0)},
            # v5.89.0: from the projection, never from data — the inverter's daily
            # registers are present only on the cycle they were read, and a 0.0
            # written on the other cycles would chart as a real reading.
            _num_state("energyBalanceKwh",         self.store.get("energy_balance_kwh", 0.0), 2),
            {"key": "modbusConnected",          "value": "True"},
            {"key": "lastUpdate",               "value": data.get("lastUpdate", "")},
        ]
        # Batch H, point 9: the six day figures, each written ONLY while it is
        # known. A figure with no reading since midnight is a place-holder 0.0
        # in the store; these states are numbers that other code and the SQL
        # history read, and a 0 written here would be taken for a reading. The
        # state keeps its last value until the first real one, as the slower
        # registers below do.
        _day_figures = (("batteryDailyChargeKwh",    "battery_charge_daily_kwh"),
                        ("batteryDailyDischargeKwh", "battery_discharge_daily_kwh"),
                        ("pvDailyKwh",               "pv_daily_kwh"),
                        ("gridDailyImportKwh",       "grid_import_daily_kwh"),
                        ("gridDailyExportKwh",       "grid_export_daily_kwh"),
                        ("homeDailyKwh",             "home_daily_kwh"))
        _day_written = 0
        for _state, _store_key in _day_figures:
            _kwh = self._day_kwh(_store_key)
            if _kwh is not None:
                states.append(_num_state(_state, _kwh, 2))
                _day_written += 1
        # Batch I (audit of batch H): and the day those six belong to. A state
        # that keeps its last value keeps YESTERDAY'S total after an outage that
        # spans midnight, and a script reading it at 6am took it for today's.
        # dailyFiguresDate goes out in this same write, and only when all six
        # did, so a reader that finds today's date there knows all six are
        # today's. The day is the one the projection is for (the daily-energy
        # object's own day, which rolls over with the figures), not the clock's:
        # figures worked out a moment before midnight must not be dated the new
        # day. With no day to give, nothing is written and the old date stands.
        # Same first-tick guard as the manager's newer states: a state added in
        # this version is not on the device until deviceStartComm has refreshed
        # its state list, and writing it early logs a red line for nothing.
        if _day_written == len(_day_figures) and "dailyFiguresDate" in dev.states:
            _de  = getattr(self, "daily_energy", None)
            _day = (_de.today_date if _de is not None else None) or self.store.get("today_date")
            if isinstance(_day, str) and len(_day) == 10:
                states.append({"key": "dailyFiguresDate", "value": _day})
        # The slower registers, each written ONLY when this snapshot carries it
        # (review 02-10-2026). After an outage longer than their cache the first
        # snapshots lacked most of them, and the defaults here wrote 0.0 C, a 0%
        # cutoff, "False" and "" into SQL history as if they were readings.
        for _key in ("emsWorkMode", "gridSensorConnected", "plantRunningState"):
            if data.get(_key) is not None:
                states.append({"key": _key, "value": str(data[_key])})
        for _key, _places in (("dischargeCutoffSoc", 1), ("batterySoh", 1),
                              ("batteryTempC", 1), ("batteryCellVoltage", 3),
                              ("batteryMaxTempC", 1), ("batteryMinTempC", 1)):
            if data.get(_key) is not None:
                states.append(_num_state(_key, _as_float(data.get(_key), 0.0), _places))
        # What the inverter keeps for itself (5.157.0). It goes with this poll's
        # homePowerWatts, so a poll without it says -1, not known: the last one
        # would be taken for a part of a figure it does not belong to.
        if "inverterLossWatts" in dev.states:
            states.append({"key": "inverterLossWatts",
                           "value": _as_int(data.get("inverterLossWatts"), -1)})
        # Per-PV-string readings (v5.67.0). Written only for strings the
        # inverter actually reported — an unreported string's states stay at
        # their last value rather than being stamped with a fabricated 0
        # (states are only meaningful alongside a present pvStrings key, and
        # a transient block failure must not chart a phantom string dropout).
        for i, s in enumerate((data.get("pvStrings") or [])[:4], start=1):
            states.append(_num_state(f"pv{i}Volts", s.get("v"), 1))
            states.append(_num_state(f"pv{i}Amps",  s.get("a"), 2))
            states.append(_num_state(f"pv{i}Watts", s.get("w"), 0))
        # Grid frequency (v5.68.0) — same rule: only when actually read.
        if data.get("gridFrequencyHz") is not None:
            states.append(_num_state("gridFrequencyHz",
                                     _as_float(data.get("gridFrequencyHz"), 0.0), 2))
        # Inverter self-diagnostics (v5.69.0), named from the official V2.7
        # protocol. Each written only when actually read.
        if data.get("pcsInternalTempC") is not None:
            states.append(_num_state("pcsInternalTempC",
                                     _as_float(data.get("pcsInternalTempC"), 0.0), 1))
        if data.get("insulationResistanceMohm") is not None:
            states.append(_num_state("insulationResistanceMohm",
                                     _as_float(data.get("insulationResistanceMohm"), 0.0), 3))
        # Grid voltage (v5.71.0). Numeric so the SQL Logger charts it — the
        # useful question is not "what is it now" but "how often does it touch
        # 253 V", which is a week of history, not a reading.
        if data.get("gridVoltageV") is not None:
            states.append(_num_state("gridVoltageV",
                                     _as_float(data.get("gridVoltageV"), 0.0), 2))
        if data.get("gridCurrentA") is not None:
            states.append(_num_state("gridCurrentA",
                                     _as_float(data.get("gridCurrentA"), 0.0), 2))
        if data.get("alarm1Raw") is not None:
            # Word 1 (30605) as a number, as before. Since 5.151.0 inverterAlarm
            # is written by _update_alarms from all twelve alarm words, named.
            states.append(_num_state("inverterAlarmRaw",
                                     _as_float(data.get("alarm1Raw"), 0.0), 0))
        # Pack balance (v5.68.0). Charting the SPREAD is the point: a single
        # reading says little, but a spread that widens week on week is a
        # cooling problem or a pack going off, and nothing else in the system
        # would show it. Written only when the inference actually held.
        # Wrapped whole: this is the write that carries SOC, and an advisory
        # figure must never be able to cost it (the v5.58.0 rule — an extra
        # on the drive path never breaks the thing it rides on).
        try:
            bal = analyse_pack_balance(data.get("batteryTempC"),
                                       data.get("batteryMaxTempC"),
                                       data.get("batteryMinTempC"),
                                       self._pack_count())
        except Exception as exc:
            self.logger.debug(f"pack-balance skipped: {exc}")
            bal = None
        if bal:
            states.append(_num_state("packTempSpreadC", bal["spread_c"], 1))
            states.append({"key": "packBalance", "value": bal["verdict"]})
        dev.updateStatesOnServer(states)
        dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)

    def _alarm_stage(self, data):
        """Run _update_alarms for one good read, never letting it cost the poll (5.151.0).

        A fault here is said once at WARNING and then at DEBUG until a reading
        goes through again, so a broken decode cannot write a line every poll.
        """
        try:
            self._update_alarms(data)
            self._alarm_stage_failed = False
        except Exception as exc:                            # noqa: BLE001
            if getattr(self, "_alarm_stage_failed", False):
                self.logger.debug(f"[Alarm] check failed again: {exc!r}")
            else:
                self._alarm_stage_failed = True
                log(f"[Alarm] Could not check the inverter alarms ({exc!r}). The "
                    f"battery is not affected; the alarm states keep their last "
                    f"values until a check goes through.", level="WARNING")

    def _alarm_watch_path(self):
        data_dir = getattr(self, "data_dir", None)
        return os.path.join(data_dir, "alarm_watch.json") if data_dir else None

    def _alarm_watch_get(self):
        """The alarm record, read from disk the first time in a run."""
        watch = getattr(self, "_alarm_watch", None)
        if watch is not None:
            return watch
        saved = None
        path = self._alarm_watch_path()
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    saved = json.load(fh)
            except (OSError, ValueError) as exc:
                log(f"[Alarm] The saved alarm record could not be read ({exc!r}), so "
                    f"it starts afresh: an alarm already standing is announced again.",
                    level="WARNING")
        self._alarm_watch = _sigen_alarms.AlarmWatch.from_dict(saved)
        return self._alarm_watch

    def _alarm_watch_save(self):
        path = self._alarm_watch_path()
        if not path:
            return
        try:
            _atomic_write_json(path, self._alarm_watch.to_dict())
        except Exception as exc:                            # noqa: BLE001
            self.logger.debug(f"[Alarm] record not saved: {exc!r}")

    def _update_alarms(self, data, now=None):
        """Name the inverter and plant alarms, fire the events and send the pushes (5.151.0).

        Reads only what read_all() already carries (the twelve alarmWordNNNNN
        keys, see sigen_alarms.py) and drives nothing: no register is written and
        no control decision reads these states. A word that was not read (or read
        0xFFFF, "not reported") judges nothing: the alarms only that word could
        carry stay as they were, and alarmNames says which registers were unread.
        A reading with no word at all changes nothing.

        States on the inverter device: inverterAlarm (clear or raised, now from
        every word, not word 1 alone), alarmNames, alarmSince (when the current
        set of alarms began, London time) and alarmWordsRaw. Events alarmRaised
        (a new alarm appears) and alarmCleared (the last one goes). While the
        grid is out, and for GRID_QUIET_AFTER_CUT_S after, a grid-side alarm first
        raised in that time gives no push and no alarmRaised (the cut's own alarm
        bit still does). alarmCleared is owed once alarmRaised has fired, or a
        message about an alarm has gone, in a spell (AlarmWatch.event_open, saved),
        and fires when the spell ends, whatever order its alarms cleared in; a
        spell of silenced grid alarms alone fires neither. The all-clear push
        needs an alarm to have been told, so it never goes without the event
        (the cut's own bit gives the event and no push: the power-cut alert owns
        that). The pushes
        are decided by AlarmWatch.push_due: one per newly raised alarm (one
        clear for ten minutes is told again on its return), one all-clear once
        the clear has held ten minutes, and, for alarms held by quiet hours or a
        failed send, one message once it can go, even if they have cleared.
        """
        reading = _sigen_alarms.decode(data)
        if reading is None:
            return
        now    = time.time() if now is None else float(now)
        watch  = self._alarm_watch_get()
        before = watch.to_dict()
        before.pop("cut_seen_at", None)
        seen_before = watch.cut_seen_at
        # Words that could not be read judge nothing: the alarms they carried
        # stay as they were, and alarmNames says which words were unread.
        carried = reading.carried(watch.names)
        names  = tuple(reading.names) + carried
        change = watch.observe(names, now)

        # A power cut: the grid-side alarms it causes are kept quiet (GRID_SIDE),
        # but only those first raised during the cut or just after it. One that
        # was standing before keeps its normal path.
        if self._alarm_cut_quiet(reading, watch, now):
            watch.silence(a.name for a in reading.alarms
                          if a.grid_side and a.name in change.raised)

        dev = self._find_device("sigenergyInverter")
        # Same first-tick guard as dailyFiguresDate: a state new in this version
        # is not on the device until deviceStartComm has refreshed its list.
        if dev is not None and "alarmNames" in dev.states:
            wanted = {
                "inverterAlarm": "raised" if names else "clear",
                "alarmNames":    _alarm_names_text(names, reading.missing,
                                                   reading.silent_registers(carried)),
                "alarmSince":    _alarm_since_text(watch.since),
                "alarmWordsRaw": reading.raw_text(),
            }
            states = [{"key": k, "value": v} for k, v in wanted.items()
                      if dev.states.get(k) != v]
            if states:
                dev.updateStatesOnServer(states)

        if change.raised:
            log(f"[Alarm] The Sigenergy system raised "
                f"{'an alarm' if len(change.raised) == 1 else _count_words(len(change.raised)) + ' alarms'}: "
                f"{_join_and(change.raised)}.", level="WARNING")
            if any(n not in watch.silenced for n in change.raised):
                self._trigger_event("alarmRaised")
                watch.event_open = True
        if change.cleared:
            log("[Alarm] Every Sigenergy alarm has cleared.")
            # alarmCleared ends exactly the spells that alarmRaised (or a message)
            # began, whatever order the alarms in it cleared in.
            if watch.event_open:
                self._trigger_event("alarmCleared")
                watch.event_open = False
        elif change.gone:
            log(f"[Alarm] {_alarm_names_text(change.gone)} "
                f"{'has' if len(change.gone) == 1 else 'have'} cleared. The Sigenergy "
                f"system still reports {_join_and(names)}.")

        prefs = getattr(self, "pluginPrefs", None) or {}
        if _as_bool(prefs.get("alarmNotify", True), True):
            pushable = tuple(a.name for a in reading.alarms
                             if a.push and a.name not in watch.silenced)
            due = watch.push_due(pushable, now, quiet=self._alarm_quiet_hours())
            if due is not None:
                kind, names_due = due
                went = watch.came_and_went() if kind != "clear" else []
                went_urgent = any(w[0] in _sigen_alarms.URGENT_NAMES for w in went)
                if kind == "raised":
                    picked  = [a for a in reading.alarms if a.name in names_due]
                    urgent  = any(a.urgent for a in picked)
                    unknown = any(not a.known for a in picked)
                    title, body = _alarm_raised_text(names_due, names, watch.raised_at,
                                                     unknown=unknown, urgent=urgent or went_urgent,
                                                     went=went)
                    priority = "1" if urgent or went_urgent else "0"
                elif kind == "went":
                    title, body = _alarm_went_text(went, names)
                    priority = "1" if went_urgent else "0"
                else:
                    title, body = _alarm_clear_text(watch.clear_since, watch.episode_start)
                    priority = "0"
                sent = bool(self._send_pushover(title, body, priority=priority))
                watch.push_result(kind, names_due, sent, now)
        after = watch.to_dict()
        after.pop("cut_seen_at", None)
        # cut_seen_at moves on every poll of a cut: it is written with the rest
        # when something else changes, and otherwise at most once a minute (a
        # restart then forgets under a minute of the ten-minute grace).
        if after != before or (
                watch.cut_seen_at != seen_before
                and abs(now - getattr(self, "_alarm_cut_saved_at", float("-inf"))) >= 60):
            self._alarm_cut_saved_at = now
            self._alarm_watch_save()

    def _alarm_cut_quiet(self, reading, watch, now):
        """True while grid-side alarms are to be kept quiet: a power cut is active,
        or ended less than GRID_QUIET_AFTER_CUT_S ago. Never past 48 hours.

        A cut is the plugin's own power-cut state (store power_cut_started_at),
        or the inverter's own grid power cut alarm. The time is kept in the watch
        so a restart does not forget it. A state that has lasted over two days is
        taken as stuck: one WARNING, the quiet is dropped and the alarms it held
        back take the normal path.
        """
        started = None
        try:
            store = getattr(self, "store", None)
            at = store.get("power_cut_started_at") if store is not None else None
            if at is not None:
                if getattr(at, "tzinfo", 1) is None:
                    at = at.replace(tzinfo=timezone.utc)
                started = at.timestamp()
        except Exception:                                   # noqa: BLE001
            started = None
        active = started is not None or any(
            a.table == "pcs1" and a.bit == 9 for a in reading.alarms)
        if not active:
            self._alarm_cut_stale_logged = False
            seen = watch.cut_seen_at
            if seen is not None and now - seen < -_sigen_alarms.GRID_QUIET_AFTER_CUT_S:
                watch.cut_seen_at = None        # saved in the future: the clock was set back
                return False
            # A small negative age (the clock stepped back a little) is inside the grace.
            return seen is not None and now - seen < _sigen_alarms.GRID_QUIET_AFTER_CUT_S
        grace = _sigen_alarms.GRID_QUIET_AFTER_CUT_S
        if (watch.cut_seen_at is None or watch.cut_since is None
                or not -grace < now - watch.cut_seen_at < grace
                or now - watch.cut_since < -grace):
            watch.cut_since = now                           # a new spell
        watch.cut_seen_at = now
        since = watch.cut_since if started is None else min(started, watch.cut_since)
        if now - since > _sigen_alarms.GRID_QUIET_MAX_CUT_S:
            if not getattr(self, "_alarm_cut_stale_logged", False):
                self._alarm_cut_stale_logged = True
                log("[Alarm] The power-cut state has lasted over two days, so it is taken "
                    "as stuck: grid alarms are no longer kept quiet.", level="WARNING")
            watch.silenced.clear()
            return False
        self._alarm_cut_stale_logged = False
        return True

    def _alarm_quiet_hours(self):
        """True inside the Pushover quiet hours; False when it cannot be told."""
        try:
            return bool(self._is_in_quiet_hours())
        except Exception:                                   # noqa: BLE001
            return False

    def _update_inverter_device_offline(self):
        """Mark inverter device as offline."""
        dev = self._find_device("sigenergyInverter")
        if dev:
            dev.updateStateOnServer("modbusConnected", value="False")
            dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOff)

    def _update_manager_device(self, decision, snapshot):
        """Push battery manager decision state to batteryManager device."""
        dev = self._find_device("batteryManager")
        if not dev:
            return

        scheduled_str = ""
        if decision.scheduled_time:
            scheduled_str = decision.scheduled_time.strftime("%H:%M")

        action_display = {
            ACTION_SELF_CONSUMPTION: "Self Consumption",
            ACTION_SOLAR_OVERFLOW:   "Solar Overflow Export",
            ACTION_START_IMPORT:     "Grid Import Active",
            ACTION_STOP_IMPORT:      "Import Stopping",
            ACTION_SCHEDULE_IMPORT:  "Import Scheduled",
            ACTION_START_EXPORT:     "Night Export Active",
            ACTION_STOP_EXPORT:      "Export Stopping",
            ACTION_VPP_EXPORT:       "VPP Export Active",
            ACTION_SAVING_SESSION:   "Saving Session Export",
            ACTION_HAPPY_HOUR_IMPORT: "Happy Hour Import",
        }.get(decision.action, decision.action)

        # Flood prevention visibility (v4.5)
        flood_target_pct  = self.store.get("flood_prev_target_soc")
        flood_active      = bool(flood_target_pct)

        # Power cut lockout visibility (v4.5)
        lockout_active    = bool(self.store.get("power_cut_lockout_active", False))
        lockout_remain_min = ""
        if lockout_active:
            prt = self.store.get("power_restored_time")
            if prt and isinstance(prt, datetime):
                # Re-promote to UTC if naive
                _prt = prt if prt.tzinfo else prt.replace(tzinfo=timezone.utc)
                _hours_since = (datetime.now(timezone.utc) - _prt).total_seconds() / 3600.0
                _hours_left  = max(0.0, POWER_CUT_LOCKOUT_HOURS - _hours_since)
                lockout_remain_min = str(int(round(_hours_left * 60)))

        # v5.14: Compute tomorrow's solar/need using the *same* logic
        # battery_manager._calculate_24h_balance() uses (lines 405-406 of
        # battery_manager.py) so external scripts that read these states
        # can never disagree with the plugin's flood-prevention gate.
        # The 12-May-2026 incident: optimiser script said "export will
        # happen" (40 kWh vs 11 kWh = 3.6x) but plugin saw 63 kWh vs 22 kWh
        # = 2.81x, just under the 3.0x gate -> no export ran.
        try:
            _local_now = snapshot.now.astimezone(ZoneInfo("Europe/London"))
        except Exception:
            _local_now = snapshot.now
        _tomorrow_weekday  = (_local_now.date() + timedelta(days=1)).weekday()
        _tomorrow_need_kwh = _need_for_weekday(snapshot, _tomorrow_weekday)
        _tomorrow_solar_kwh = snapshot.corrected_tomorrow_kwh

        # currentAction and currentMode deliberately keep their existing tokens — seven
        # HTML sites and a List enum key off those strings, and a hold is not a new
        # action, it is self-consumption with a reason. The reason is where it shows.
        _bank_first_holding = bool(getattr(decision, "bank_first_holding", False))
        # Publish the CONFIGURED gate whether or not the hold is currently biting.
        # The decision only carries a gate while it is holding, and publishing that
        # 0.0 the rest of the time would put a number on the device that means
        # nothing — which a reader will take to mean the gate is zero. Read the pref
        # instead, and show a real level all day.
        _bank_first_gate    = min(SOLAR_OVERFLOW_BANK_FIRST_SOC_MAX,
                                  max(0.0, _as_float(
                                      self.pluginPrefs.get("solarOverflowBankFirstSoc"),
                                      SOLAR_OVERFLOW_BANK_FIRST_SOC_PCT)))
        _reason_display     = (
            f"Banking first to {_bank_first_gate:.0f}% - daytime export held | {decision.reason}"
            if _bank_first_holding else decision.reason
        )

        soc_at_dawn, dawn_viable = self._dawn_states(decision)

        states = [
            {"key": "managerStatus",       "value": "Running" if not self.store["vpp_active"] else "VPP Active"},
            {"key": "currentAction",       "value": action_display},
            # currentMode (List enum) appended below, guarded — see note before
            # the updateStatesOnServer call.
            {"key": "currentReason",       "value": _reason_display[:255]},
            # Both blank when there is no answer, never a default True or a 0
            # (CliveS, 10-Nov-2026: blank rather than keep the last answer; on
            # 01-Nov-2026 the morning brief repeated a 0 as "about 0% full by the
            # time the panels get going"). See _dawn_states.
            {"key": "dawnViable",          "value": dawn_viable},
            {"key": "socAtDawn",           "value": soc_at_dawn},
            {"key": "importActive",        "value": str(self.store["import_active"])},
            {"key": "importScheduled",     "value": str(bool(self.store["import_scheduled_time"]))},
            {"key": "importScheduledTime", "value": scheduled_str},
            {"key": "importKwh",           "value": str(round(decision.import_kwh, 2))},
            {"key": "exportActive",        "value": str(self.store["export_active"])},
            {"key": "exportKw",            "value": str(round(decision.export_kw, 1))},
            {"key": "floodPrevActive",     "value": str(flood_active)},
            {"key": "floodPrevTarget",     "value": str(flood_target_pct) if flood_active else ""},
            {"key": "powerCutLockoutActive",        "value": str(lockout_active)},
            {"key": "powerCutLockoutRemainingMin",  "value": lockout_remain_min},
            {"key": "tariffActive",        "value": snapshot.tariff.tariff_key},
            {"key": "rateToday",           "value": str(snapshot.tariff.today_rate_p or "")},
            {"key": "rateTomorrow",        "value": str(snapshot.tariff.tomorrow_rate_p or "")},
            {"key": "tomorrowSolarKwh",    "value": round(_tomorrow_solar_kwh, 2)},
            {"key": "tomorrowNeedKwh",     "value": round(_tomorrow_need_kwh, 1)},
            {"key": "pvTrackingPct",       "value": _pv_tracking_pct(self.store.get("pv_track_ratio"))},
            {"key": "lastUpdate",          "value": datetime.now().strftime("%H:%M:%S")},
        ]
        # v5.90.0. Review 06-12-2026: written only once it is known. It used to
        # read 0.0 until the first plan, which says "the house needs nothing
        # today"; now the state keeps its last real figure until there is one.
        need_today = _finite_or_none(self.store.get("need_today_kwh"), 3)
        if need_today is not None:
            states.append({"key": "needTodayKwh", "value": round(need_today, 1)})
        # currentMode is a List-enum registered ASYNCHRONOUSLY after the
        # stateListOrDisplayStateIdChanged() call in deviceStartComm. On the
        # very first evaluate tick right after a plugin restart it may not be
        # registered yet, and writing it then logs a spurious red
        #   device "Battery Manager" state key currentMode not defined
        # ERROR (the rest of the batch still applies, so it's harmless — but it
        # breaks the "no alarming red lines for expected conditions" rule). Only
        # include it once the state actually exists; the next tick (<=60s) writes
        # the real mode, so nothing is lost.
        if "currentMode" in dev.states:
            states.append({"key": "currentMode",
                           "value": ACTION_MODE_TOKEN.get(decision.action, "selfConsumption")})
        # v5.78.0. Same first-tick guard as currentMode above — a state added in
        # this version is not registered until stateListOrDisplayStateIdChanged
        # has run, and writing it early logs a red line for nothing.
        if "happyHourActive" in dev.states:
            states.append({"key": "happyHourActive",
                           "value": str(bool(self.store.get("happy_hour_import_active")))})
        if "happyHourFreeKwhLast" in dev.states:
            states.append({"key": "happyHourFreeKwhLast",
                           "value": round(float(self.store.get("happy_hour_free_kwh", 0.0) or 0.0), 2)})
        # -1 stands for "not reported yet", because an Integer state cannot hold
        # None and 0 is a real balance that means something quite different. The
        # distinction matters: 0 tokens is "earn some", unknown is "ask Octopus".
        if "happyHourTokens" in dev.states:
            _tok = self.store.get("happy_hour_tokens")
            states.append({"key": "happyHourTokens",
                           "value": int(_tok) if _tok is not None else -1})
        if "awayMode" in dev.states:
            states.append({"key": "awayMode",
                           "value": str(bool(self.store.get("away_active")))})
        # v5.79.0. Same first-tick guard again — these three did not exist before
        # this version, so on the tick straight after the upgrade they are not yet
        # registered.
        if "bankFirstActive" in dev.states:
            states.append({"key": "bankFirstActive", "value": str(_bank_first_holding)})
        if "bankFirstTargetSoc" in dev.states:
            states.append({"key": "bankFirstTargetSoc",
                           "value": str(round(_bank_first_gate, 1))})
        if "bankFirstForecastKwh" in dev.states:
            states.append({"key": "bankFirstForecastKwh",
                           "value": str(round(float(snapshot.raw_today_kwh or 0.0), 1))})
        dev.updateStatesOnServer(states)

    def _update_forecast_device(self, data):
        """Push Open-Meteo forecast to solarForecast device."""
        dev = self._find_device("solarForecast")
        if not dev:
            return
        states = [
            {"key": "todayKwh",             "value": str(data.get("todayKwh", 0.0))},
            {"key": "tomorrowKwh",          "value": str(data.get("tomorrowKwh", 0.0))},
            {"key": "correctedTodayKwh",    "value": str(data.get("correctedTodayKwh", 0.0))},
            {"key": "correctedTomorrowKwh", "value": str(data.get("correctedTomorrowKwh", 0.0))},
            {"key": "biasFactor",           "value": str(data.get("biasFactor", 1.0))},
            {"key": "remainingTodayKwh",    "value": str(data.get("remainingTodayKwh", 0.0))},
            {"key": "currentHourWatts",     "value": str(data.get("currentHourWatts", 0))},
            {"key": "nextHourWatts",        "value": str(data.get("nextHourWatts", 0))},
            {"key": "forecastStatus",       "value": str(data.get("forecastStatus", ""))},
            {"key": "lastUpdate",           "value": data.get("lastUpdate", "")},
        ]
        dev.updateStatesOnServer(states)

    def _sigenergy_folder_id(self) -> int:
        """Return the Sigenergy variable folder ID, creating the folder if it
        doesn't exist yet (fresh installs would otherwise dump 25+ plugin
        variables at the root of the Variables window).  Falls back to 0
        (root) only if the create itself fails.

        Result is cached on the instance after the first successful lookup so
        the half-hourly variable-write path doesn't re-scan every folder.
        The cache is invalidated when the folder cannot be resolved and again
        on plugin restart (instance is fresh).
        """
        cached = getattr(self, "_sigen_folder_id_cache", None)
        if cached is not None:
            return cached
        result = 0
        try:
            for fid in indigo.variables.folders:
                f = indigo.variables.folders[fid]
                if f.name.lower() in ("sigenergy", "sigen energy", "sigen"):
                    result = f.id
                    break
        except Exception:
            result = 0
        if not result:
            # No existing folder — create it so plugin variables stay grouped.
            try:
                folder = indigo.variables.folder.create("Sigenergy")
                result = folder.id
                log(f"[Energy Vars] Created 'Sigenergy' variable folder (id={result})")
            except Exception as exc:
                self.logger.warning(f"[Energy Vars] Could not create 'Sigenergy' folder: {exc}")
                result = 0
        # Only cache successful hits — a 0 result means the create failed and
        # we want a future call to retry rather than pin variables to root.
        if result:
            self._sigen_folder_id_cache = result
        return result

    def _ensure_var(self, name: str, folder_id: int) -> int:
        """
        Return the Indigo variable ID for `name`, creating it in `folder_id`
        if it does not already exist. Caches the result in self._energy_var_ids.
        """
        if name in self._energy_var_ids:
            return self._energy_var_ids[name]
        # Look up by name
        try:
            v = indigo.variables[name]
            self._energy_var_ids[name] = v.id
            return v.id
        except KeyError:
            pass
        # Create it
        try:
            v = indigo.variable.create(name, value="", folder=folder_id)
            self._energy_var_ids[name] = v.id
            log(f"[Energy Vars] Created variable '{name}' (id={v.id})")
            return v.id
        except Exception as exc:
            log(f"[Energy Vars] Could not create '{name}': {exc}", level="WARNING")
            return 0

    def _find_device(self, type_id):
        """Find the first enabled device of a given typeId."""
        for dev in indigo.devices.iter("self"):
            if dev.deviceTypeId == type_id and dev.enabled:
                return dev
        return None
